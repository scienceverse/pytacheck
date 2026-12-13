/*
 * Fast C Aho-Corasick multi-pattern byte scanner (metacheck._scan_c).
 *
 * Builds an immutable goto-table DFA over UTF-8 literal patterns and scans
 * batches of Python strings in one C pass without per-character Python loops.
 * Supports optional ASCII case-folding inside the transition table (zero extra
 * string copies). Used as a lossless prefilter for:
 *   - keys._key_present() (498 betterleaks keywords)
 *   - _repo_check._repository_links() (21 repository families)
 *   - _r/regex.py & core/doc.py literal prefiltering
 *
 * Uses the Python 3.11 limited C API (abi3), like _rdata_c and _rparse_c.
 */
#define Py_LIMITED_API 0x030B0000
#define PY_SSIZE_T_CLEAN
#include <Python.h>
#include <stdint.h>
#include <stdlib.h>
#include <string.h>

typedef struct {
    int32_t next[256];
    int32_t fail;
    int32_t out_offset;
    int32_t out_count;
} ACState;

typedef struct {
    ACState *states;
    int32_t n_states;
    int32_t *outs;       /* flattened pattern IDs per state */
    int32_t n_outs;
    int32_t n_pats;
    int32_t ignore_case;
    int32_t max_group;
    int32_t *groups;     /* optional pattern_id -> group_id map */
} ACAutomaton;

typedef struct {
    int32_t pat_id;
    int32_t next;
} TempOut;

static const char *AC_CAPSULE_NAME = "metacheck._scan_c.ACAutomaton";

static inline uint8_t ascii_lower(uint8_t c) {
    return (c >= 'A' && c <= 'Z') ? (uint8_t)(c + ('a' - 'A')) : c;
}

static void ac_free(ACAutomaton *ac) {
    if (!ac) return;
    free(ac->states);
    free(ac->outs);
    free(ac->groups);
    free(ac);
}

static void ac_capsule_destructor(PyObject *capsule) {
    ACAutomaton *ac = (ACAutomaton *)PyCapsule_GetPointer(capsule, AC_CAPSULE_NAME);
    if (ac) {
        ac_free(ac);
    }
}

static int32_t tmp_add_state(ACState **states, int32_t *n, int32_t *cap, int32_t **out_heads) {
    if (*n == *cap) {
        int32_t ncap = (*cap) ? (*cap) * 2 : 256;
        ACState *ns = (ACState *)realloc(*states, (size_t)ncap * sizeof(ACState));
        if (!ns) return -1;
        *states = ns;
        int32_t *nh = (int32_t *)realloc(*out_heads, (size_t)ncap * sizeof(int32_t));
        if (!nh) return -1;
        *out_heads = nh;
        *cap = ncap;
    }
    int32_t id = (*n)++;
    memset((*states)[id].next, 0, sizeof((*states)[id].next));
    (*states)[id].fail = 0;
    (*states)[id].out_offset = 0;
    (*states)[id].out_count = 0;
    (*out_heads)[id] = -1;
    return id;
}

static int tmp_add_out(TempOut **outs, int32_t *n, int32_t *cap, int32_t *out_heads, int32_t st, int32_t pat_id) {
    /* Avoid duplicate pat_id on same state */
    for (int32_t o = out_heads[st]; o != -1; o = (*outs)[o].next) {
        if ((*outs)[o].pat_id == pat_id) return 0;
    }
    if (*n == *cap) {
        int32_t ncap = (*cap) ? (*cap) * 2 : 256;
        TempOut *no = (TempOut *)realloc(*outs, (size_t)ncap * sizeof(TempOut));
        if (!no) return -1;
        *outs = no;
        *cap = ncap;
    }
    int32_t oid = (*n)++;
    (*outs)[oid].pat_id = pat_id;
    (*outs)[oid].next = out_heads[st];
    out_heads[st] = oid;
    return 0;
}

static inline Py_ssize_t fast_size(PyObject *seq) {
    return PyList_Check(seq) ? PyList_Size(seq) : PyTuple_Size(seq);
}

static inline PyObject *fast_get(PyObject *seq, Py_ssize_t i) {
    return PyList_Check(seq) ? PyList_GetItem(seq, i) : PyTuple_GetItem(seq, i);
}

static PyObject *py_build(PyObject *self, PyObject *args, PyObject *kwds) {
    static char *kwlist[] = {"patterns", "ignore_case", "groups", NULL};
    PyObject *pats_obj = NULL;
    int ignore_case = 0;
    PyObject *groups_obj = Py_None;
    (void)self;

    if (!PyArg_ParseTupleAndKeywords(args, kwds, "O|pO", kwlist, &pats_obj, &ignore_case, &groups_obj)) {
        return NULL;
    }

    PyObject *seq = PySequence_Fast(pats_obj, "patterns must be a sequence");
    if (!seq) return NULL;
    Py_ssize_t n_pats_sz = fast_size(seq);
    if (n_pats_sz > INT32_MAX / 2) {
        Py_DECREF(seq);
        PyErr_SetString(PyExc_ValueError, "too many patterns");
        return NULL;
    }
    int32_t n_pats = (int32_t)n_pats_sz;

    int32_t *groups = NULL;
    int32_t max_group = n_pats;
    if (groups_obj != Py_None) {
        PyObject *gseq = PySequence_Fast(groups_obj, "groups must be a sequence");
        if (!gseq) {
            Py_DECREF(seq);
            return NULL;
        }
        if (fast_size(gseq) != n_pats_sz) {
            Py_DECREF(gseq);
            Py_DECREF(seq);
            PyErr_SetString(PyExc_ValueError, "groups length must match patterns");
            return NULL;
        }
        groups = (int32_t *)malloc((size_t)(n_pats > 0 ? n_pats : 1) * sizeof(int32_t));
        if (!groups) {
            Py_DECREF(gseq);
            Py_DECREF(seq);
            return PyErr_NoMemory();
        }
        max_group = 0;
        for (int32_t i = 0; i < n_pats; i++) {
            PyObject *item = fast_get(gseq, i);
            long g = PyLong_AsLong(item);
            if (g == -1 && PyErr_Occurred()) {
                free(groups);
                Py_DECREF(gseq);
                Py_DECREF(seq);
                return NULL;
            }
            if (g < 0 || g > INT32_MAX / 2) {
                free(groups);
                Py_DECREF(gseq);
                Py_DECREF(seq);
                PyErr_SetString(PyExc_ValueError, "group id out of range");
                return NULL;
            }
            groups[i] = (int32_t)g;
            if ((int32_t)g + 1 > max_group) max_group = (int32_t)g + 1;
        }
        Py_DECREF(gseq);
    }

    ACState *states = NULL;
    int32_t *out_heads = NULL;
    int32_t n_states = 0, cap_states = 0;
    TempOut *touts = NULL;
    int32_t n_touts = 0, cap_touts = 0;

    if (tmp_add_state(&states, &n_states, &cap_states, &out_heads) < 0) {
        free(groups);
        Py_DECREF(seq);
        return PyErr_NoMemory();
    }

    /* Insert patterns into trie */
    for (int32_t p = 0; p < n_pats; p++) {
        PyObject *item = fast_get(seq, p);
        const char *buf = NULL;
        Py_ssize_t len = 0;
        if (PyBytes_Check(item)) {
            if (PyBytes_AsStringAndSize(item, (char **)&buf, &len) < 0) {
                goto fail_build;
            }
        } else if (PyUnicode_Check(item)) {
            buf = PyUnicode_AsUTF8AndSize(item, &len);
            if (!buf) goto fail_build;
        } else {
            PyErr_SetString(PyExc_TypeError, "patterns must be str or bytes");
            goto fail_build;
        }
        if (len <= 0) continue;
        int32_t cur = 0;
        for (Py_ssize_t i = 0; i < len; i++) {
            uint8_t c = (uint8_t)buf[i];
            if (ignore_case) c = ascii_lower(c);
            if (states[cur].next[c] == 0) {
                int32_t nxt = tmp_add_state(&states, &n_states, &cap_states, &out_heads);
                if (nxt < 0) {
                    PyErr_NoMemory();
                    goto fail_build;
                }
                states[cur].next[c] = nxt;
            }
            cur = states[cur].next[c];
        }
        if (tmp_add_out(&touts, &n_touts, &cap_touts, out_heads, cur, p) < 0) {
            PyErr_NoMemory();
            goto fail_build;
        }
    }
    Py_DECREF(seq);
    seq = NULL;

    /* BFS failure links + full DFA goto completion */
    int32_t *q = (int32_t *)malloc((size_t)n_states * sizeof(int32_t));
    if (!q) {
        PyErr_NoMemory();
        goto fail_build;
    }
    int32_t qh = 0, qt = 0;
    for (int c = 0; c < 256; c++) {
        int32_t v = states[0].next[c];
        if (v != 0) {
            states[v].fail = 0;
            q[qt++] = v;
        }
    }
    while (qh < qt) {
        int32_t u = q[qh++];
        int32_t f = states[u].fail;
        for (int c = 0; c < 256; c++) {
            int32_t v = states[u].next[c];
            if (v != 0) {
                int32_t fv = states[f].next[c];
                states[v].fail = fv;
                for (int32_t o = out_heads[fv]; o != -1; o = touts[o].next) {
                    if (tmp_add_out(&touts, &n_touts, &cap_touts, out_heads, v, touts[o].pat_id) < 0) {
                        free(q);
                        PyErr_NoMemory();
                        goto fail_build;
                    }
                }
                q[qt++] = v;
            } else {
                states[u].next[c] = states[f].next[c];
            }
        }
    }
    free(q);

    /* If ignore_case, fold uppercase transition entries directly into every state's goto table
     * so the scan loop needs ZERO branch/table lookups per byte! */
    if (ignore_case) {
        for (int32_t s = 0; s < n_states; s++) {
            for (int c = 'A'; c <= 'Z'; c++) {
                states[s].next[c] = states[s].next[c + ('a' - 'A')];
            }
        }
    }

    /* Flatten outputs into one compact contiguous array */
    int32_t *flat_outs = NULL;
    int32_t flat_n = 0;
    if (n_touts > 0) {
        flat_outs = (int32_t *)malloc((size_t)n_touts * sizeof(int32_t));
        if (!flat_outs) {
            PyErr_NoMemory();
            goto fail_build;
        }
        for (int32_t s = 0; s < n_states; s++) {
            states[s].out_offset = flat_n;
            int32_t cnt = 0;
            for (int32_t o = out_heads[s]; o != -1; o = touts[o].next) {
                flat_outs[flat_n++] = touts[o].pat_id;
                cnt++;
            }
            states[s].out_count = cnt;
        }
    }
    free(out_heads);
    free(touts);

    ACAutomaton *ac = (ACAutomaton *)calloc(1, sizeof(ACAutomaton));
    if (!ac) {
        free(states);
        free(flat_outs);
        free(groups);
        return PyErr_NoMemory();
    }
    ac->states = states;
    ac->n_states = n_states;
    ac->outs = flat_outs;
    ac->n_outs = flat_n;
    ac->n_pats = n_pats;
    ac->ignore_case = ignore_case;
    ac->max_group = max_group;
    ac->groups = groups;

    PyObject *cap = PyCapsule_New(ac, AC_CAPSULE_NAME, ac_capsule_destructor);
    if (!cap) {
        ac_free(ac);
        return NULL;
    }
    return cap;

fail_build:
    Py_XDECREF(seq);
    free(states);
    free(out_heads);
    free(touts);
    free(groups);
    return NULL;
}

/* Scan a sequence of str/None and return sorted unique matched pattern (or group) IDs */
static PyObject *py_find_any(PyObject *self, PyObject *args) {
    PyObject *cap = NULL;
    PyObject *texts_obj = NULL;
    int use_groups = 0;
    (void)self;

    if (!PyArg_ParseTuple(args, "OO|p", &cap, &texts_obj, &use_groups)) {
        return NULL;
    }
    ACAutomaton *ac = (ACAutomaton *)PyCapsule_GetPointer(cap, AC_CAPSULE_NAME);
    if (!ac) return NULL;

    PyObject *seq = PySequence_Fast(texts_obj, "texts must be a sequence");
    if (!seq) return NULL;
    Py_ssize_t n_texts = fast_size(seq);

    int32_t n_slots = (use_groups && ac->groups) ? ac->max_group : ac->n_pats;
    if (n_slots <= 0 || n_texts == 0) {
        Py_DECREF(seq);
        return PyList_New(0);
    }

    /* Extract UTF-8 pointers while holding the GIL, then scan with GIL released! */
    const uint8_t **ptrs = (const uint8_t **)malloc((size_t)n_texts * sizeof(const uint8_t *));
    Py_ssize_t *lens = (Py_ssize_t *)malloc((size_t)n_texts * sizeof(Py_ssize_t));
    uint8_t *seen = (uint8_t *)calloc((size_t)n_slots, 1);
    if (!ptrs || !lens || !seen) {
        free(ptrs);
        free(lens);
        free(seen);
        Py_DECREF(seq);
        return PyErr_NoMemory();
    }

    Py_ssize_t n_valid = 0;
    for (Py_ssize_t i = 0; i < n_texts; i++) {
        PyObject *item = fast_get(seq, i);
        if (item == Py_None) continue;
        if (PyUnicode_Check(item)) {
            Py_ssize_t sz = 0;
            const char *p = PyUnicode_AsUTF8AndSize(item, &sz);
            if (!p) {
                free(ptrs); free(lens); free(seen); Py_DECREF(seq);
                return NULL;
            }
            if (sz > 0) {
                ptrs[n_valid] = (const uint8_t *)p;
                lens[n_valid] = sz;
                n_valid++;
            }
        } else if (PyBytes_Check(item)) {
            char *p = NULL;
            Py_ssize_t sz = 0;
            if (PyBytes_AsStringAndSize(item, &p, &sz) < 0) {
                free(ptrs); free(lens); free(seen); Py_DECREF(seq);
                return NULL;
            }
            if (sz > 0) {
                ptrs[n_valid] = (const uint8_t *)p;
                lens[n_valid] = sz;
                n_valid++;
            }
        }
    }

    const ACState *states = ac->states;
    const int32_t *outs = ac->outs;
    const int32_t *groups = (use_groups && ac->groups) ? ac->groups : NULL;
    int32_t hit_count = 0;

    Py_BEGIN_ALLOW_THREADS
    for (Py_ssize_t t = 0; t < n_valid; t++) {
        const uint8_t *buf = ptrs[t];
        Py_ssize_t len = lens[t];
        int32_t cur = 0;
        for (Py_ssize_t i = 0; i < len; i++) {
            cur = states[cur].next[buf[i]];
            int32_t cnt = states[cur].out_count;
            if (cnt > 0) {
                int32_t off = states[cur].out_offset;
                for (int32_t k = 0; k < cnt; k++) {
                    int32_t pid = outs[off + k];
                    int32_t slot = groups ? groups[pid] : pid;
                    if (!seen[slot]) {
                        seen[slot] = 1;
                        hit_count++;
                    }
                }
            }
        }
        if (hit_count == n_slots) break;
    }
    Py_END_ALLOW_THREADS

    PyObject *result = PyList_New(hit_count);
    if (result) {
        Py_ssize_t pos = 0;
        for (int32_t s = 0; s < n_slots; s++) {
            if (seen[s]) {
                PyObject *val = PyLong_FromLong((long)s);
                if (!val) {
                    Py_DECREF(result);
                    result = NULL;
                    break;
                }
                if (PyList_SetItem(result, pos++, val) < 0) {
                    Py_DECREF(result);
                    result = NULL;
                    break;
                }
            }
        }
    }

    free(ptrs);
    free(lens);
    free(seen);
    Py_DECREF(seq);
    return result;
}

/* Scan a sequence of str/None and return the indices of rows matching at least one pattern.
 * Optional third arg `row_indices` restricts scanning to a subset of row indices (for Doc masks).
 */
static PyObject *py_row_hits(PyObject *self, PyObject *args) {
    PyObject *cap = NULL;
    PyObject *texts_obj = NULL;
    PyObject *subset_obj = Py_None;
    (void)self;

    if (!PyArg_ParseTuple(args, "OO|O", &cap, &texts_obj, &subset_obj)) {
        return NULL;
    }
    ACAutomaton *ac = (ACAutomaton *)PyCapsule_GetPointer(cap, AC_CAPSULE_NAME);
    if (!ac) return NULL;

    PyObject *seq = PySequence_Fast(texts_obj, "texts must be a sequence");
    if (!seq) return NULL;
    Py_ssize_t n_texts = fast_size(seq);
    if (n_texts == 0 || ac->n_pats == 0) {
        Py_DECREF(seq);
        return PyList_New(0);
    }

    PyObject *sub_seq = NULL;
    Py_ssize_t n_work = n_texts;
    if (subset_obj != Py_None) {
        sub_seq = PySequence_Fast(subset_obj, "rows must be a sequence");
        if (!sub_seq) {
            Py_DECREF(seq);
            return NULL;
        }
        n_work = fast_size(sub_seq);
    }
    if (n_work == 0) {
        Py_XDECREF(sub_seq);
        Py_DECREF(seq);
        return PyList_New(0);
    }

    const uint8_t **ptrs = (const uint8_t **)malloc((size_t)n_work * sizeof(const uint8_t *));
    Py_ssize_t *lens = (Py_ssize_t *)malloc((size_t)n_work * sizeof(Py_ssize_t));
    Py_ssize_t *row_ids = (Py_ssize_t *)malloc((size_t)n_work * sizeof(Py_ssize_t));
    uint8_t *matched = (uint8_t *)calloc((size_t)n_work, 1);
    if (!ptrs || !lens || !row_ids || !matched) {
        free(ptrs); free(lens); free(row_ids); free(matched);
        Py_XDECREF(sub_seq);
        Py_DECREF(seq);
        return PyErr_NoMemory();
    }

    Py_ssize_t n_valid = 0;
    for (Py_ssize_t j = 0; j < n_work; j++) {
        Py_ssize_t idx = j;
        if (sub_seq) {
            idx = PyLong_AsSsize_t(fast_get(sub_seq, j));
            if (idx == -1 && PyErr_Occurred()) {
                free(ptrs); free(lens); free(row_ids); free(matched);
                Py_DECREF(sub_seq); Py_DECREF(seq);
                return NULL;
            }
            if (idx < 0 || idx >= n_texts) continue;
        }
        PyObject *item = fast_get(seq, idx);
        if (item == Py_None) continue;
        if (PyUnicode_Check(item)) {
            Py_ssize_t sz = 0;
            const char *p = PyUnicode_AsUTF8AndSize(item, &sz);
            if (!p) {
                free(ptrs); free(lens); free(row_ids); free(matched);
                Py_XDECREF(sub_seq); Py_DECREF(seq);
                return NULL;
            }
            if (sz > 0) {
                ptrs[n_valid] = (const uint8_t *)p;
                lens[n_valid] = sz;
                row_ids[n_valid] = idx;
                n_valid++;
            }
        }
    }

    const ACState *states = ac->states;
    Py_ssize_t hit_count = 0;

    Py_BEGIN_ALLOW_THREADS
    for (Py_ssize_t t = 0; t < n_valid; t++) {
        const uint8_t *buf = ptrs[t];
        Py_ssize_t len = lens[t];
        int32_t cur = 0;
        for (Py_ssize_t i = 0; i < len; i++) {
            cur = states[cur].next[buf[i]];
            if (states[cur].out_count > 0) {
                matched[t] = 1;
                hit_count++;
                break;
            }
        }
    }
    Py_END_ALLOW_THREADS

    PyObject *result = PyList_New(hit_count);
    if (result) {
        Py_ssize_t pos = 0;
        for (Py_ssize_t t = 0; t < n_valid; t++) {
            if (matched[t]) {
                PyObject *val = PyLong_FromSsize_t(row_ids[t]);
                if (!val) {
                    Py_DECREF(result);
                    result = NULL;
                    break;
                }
                if (PyList_SetItem(result, pos++, val) < 0) {
                    Py_DECREF(result);
                    result = NULL;
                    break;
                }
            }
        }
    }

    free(ptrs);
    free(lens);
    free(row_ids);
    free(matched);
    Py_XDECREF(sub_seq);
    Py_DECREF(seq);
    return result;
}

static PyMethodDef scan_methods[] = {
    {"build", (PyCFunction)py_build, METH_VARARGS | METH_KEYWORDS,
     "Build an immutable Aho-Corasick DFA capsule from patterns."},
    {"find_any", py_find_any, METH_VARARGS,
     "Scan texts and return sorted unique matched pattern or group IDs."},
    {"row_hits", py_row_hits, METH_VARARGS,
     "Scan texts (or a subset of row indices) and return row indices with any match."},
    {NULL, NULL, 0, NULL}
};

static struct PyModuleDef scan_module = {
    PyModuleDef_HEAD_INIT,
    "_scan_c",
    "Fast C Aho-Corasick multi-pattern byte scanner (abi3).",
    -1,
    scan_methods
};

PyMODINIT_FUNC PyInit__scan_c(void) {
    return PyModule_Create(&scan_module);
}
