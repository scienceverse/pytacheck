/*
 * Fast C validator for R 4.5.3 syntax (metacheck.codecheck._rparse_c).
 *
 * Mirrors the ASCII fast path of R's lexer (src/main/gram.y) and bison LALR
 * driver in _rparse.py, using the exact same bison tables loaded once via
 * setup(). Returns 1 ONLY when the input is guaranteed valid R syntax (no
 * syntax error, no lex error, no repeated formal argument, valid pipe RHS).
 *
 * On ANY syntax/lex error, non-ASCII byte outside comments, raw string,
 * #line directive, pipe placeholder (_), pipebind (=>), unusual escape, hex
 * float, nested function inside a formal default, or stack limit, it returns 0
 * so the caller falls back to the full Python _Parser, which produces R's
 * exact error message (or parses exotic valid syntax).
 *
 * Uses the Python 3.11 limited C API (abi3), like metacheck.datacheck._rdata_c.
 */
#define Py_LIMITED_API 0x030B0000
#define PY_SSIZE_T_CLEAN
#include <Python.h>
#include <stdint.h>
#include <stdlib.h>
#include <string.h>

/* Token numbers matching _rparse.py / R gram.c */
#define R_EOF            (-1)
#define END_OF_INPUT     258
#define ERROR_TOK        259
#define STR_CONST        260
#define NUM_CONST        261
#define NULL_CONST       262
#define SYMBOL           263
#define FUNCTION_TOK     264
#define INCOMPLETE_STR   265
#define LEFT_ASSIGN      266
#define EQ_ASSIGN        267
#define RIGHT_ASSIGN     268
#define LBB              269
#define FOR_TOK          270
#define IN_TOK           271
#define IF_TOK           272
#define ELSE_TOK         273
#define WHILE_TOK        274
#define NEXT_TOK         275
#define BREAK_TOK        276
#define REPEAT_TOK       277
#define GT_TOK           278
#define GE_TOK           279
#define LT_TOK           280
#define LE_TOK           281
#define EQ_TOK           282
#define NE_TOK           283
#define AND_TOK          284
#define OR_TOK           285
#define AND2_TOK         286
#define OR2_TOK          287
#define NS_GET           288
#define NS_GET_INT       289
#define PIPE_TOK         299
#define PLACEHOLDER_TOK  300
#define PIPEBIND_TOK     301
#define SPECIAL_TOK      306

#define YYEMPTY          (-2)
#define YYEOF            0
#define YYERROR_TOK      256
#define SYM_YYERROR      1
#define SYM_YYUNDEF      2

#define MAX_STACK        512
#define MAX_CTX          512
#define MAX_FORMALS      256
#define MAX_PUSHBACK     16

/* Value kinds for the two semantic checks (pipe RHS & repeated formals) */
#define VK_NONE          0
#define VK_SYM           1  /* plain non-special SYMBOL (valid as pipe RHS fun) */
#define VK_SYM_SPECIAL   2  /* SYMBOL in _SPECIAL_SYMBOLS (e.g. 'return' or backtick) */
#define VK_NS_SYM        3  /* Lang from rules 56..67 (::, :::, $, @) */
#define VK_CALL_OK       4  /* function call valid as RHS of |> (no placeholder) */
#define VK_FORMALS       5  /* formlist slice in formals pool */
#define VK_PH            6  /* bare _ placeholder token */
#define VK_SUB_PH        7  /* named arg with direct _ placeholder (e.g. a = _) */
#define VK_SUBLIST       8  /* sublist with a=ph_count (0 or 1) */
#define VK_CALL_PH       9  /* function call with 1 valid named _ placeholder */

#define ESCAPED_SYM_LEN  UINT32_MAX

/* Bison LALR tables loaded once from _rparse_tables */
typedef struct {
    int loaded;
    int32_t yyfinal;
    int32_t yylast;
    int32_t yyntokens;
    int32_t yymaxutok;
    int32_t yypact_ninf;
    int32_t yytable_ninf;
    int32_t *yytranslate;
    Py_ssize_t yytranslate_len;
    int32_t *yypact;
    Py_ssize_t yypact_len;
    int32_t *yydefact;
    Py_ssize_t yydefact_len;
    int32_t *yypgoto;
    Py_ssize_t yypgoto_len;
    int32_t *yydefgoto;
    Py_ssize_t yydefgoto_len;
    int32_t *yytable;
    Py_ssize_t yytable_len;
    int32_t *yycheck;
    Py_ssize_t yycheck_len;
    int32_t *yyr1;
    Py_ssize_t yyr1_len;
    int32_t *yyr2;
    Py_ssize_t yyr2_len;
} Tables;

static Tables T = {0};

typedef struct {
    uint8_t kind;
    uint8_t has_ph;
    uint32_t a;  /* sym offset or formals start or sublist ph_count */
    uint32_t b;  /* sym length (or ESCAPED_SYM_LEN) or formals count */
} Val;

typedef struct {
    const uint8_t *data;
    size_t n;
    size_t pos;
    int pb[MAX_PUSHBACK];
    int pb_len;
    int col_zero;  /* 1 iff we are at the start of a line (before col 1) */
    int prev_col_zero[MAX_PUSHBACK];
    int prev_pos;

    char ctx[MAX_CTX];
    int ctx_len;
    int saved_token;
    Val saved_val;
    int eat_lines;

    Val yylval;
    int bail;

    uint32_t formal_off[MAX_FORMALS];
    uint32_t formal_len[MAX_FORMALS];
    uint32_t formal_top;
} Parser;

static inline int p_getc(Parser *p) {
    int c;
    if (p->pb_len > 0) {
        c = p->pb[--p->pb_len];
    } else if (p->pos < p->n) {
        c = p->data[p->pos++];
    } else {
        c = R_EOF;
    }
    p->prev_pos = (p->prev_pos + 1) & (MAX_PUSHBACK - 1);
    p->prev_col_zero[p->prev_pos] = p->col_zero;
    if (c == 0x0A) {
        p->col_zero = 1;
    } else if (c != R_EOF) {
        p->col_zero = 0;
    }
    return c;
}

static inline void p_ungetc(Parser *p, int c) {
    p->col_zero = p->prev_col_zero[p->prev_pos];
    p->prev_pos = (p->prev_pos + MAX_PUSHBACK - 1) & (MAX_PUSHBACK - 1);
    if (p->pb_len >= MAX_PUSHBACK) {
        p->bail = 1;
        return;
    }
    p->pb[p->pb_len++] = c;
}

static inline int p_nextchar(Parser *p, int expect) {
    int c = p_getc(p);
    if (c == expect) return 1;
    p_ungetc(p, c);
    return 0;
}

static inline int p_typeofnext(Parser *p) {
    int c = p_getc(p);
    int k = (c >= '0' && c <= '9') ? 1 : 2;
    p_ungetc(p, c);
    return k;
}

static inline int is_ascii_alpha(int c) {
    return (c >= 'A' && c <= 'Z') || (c >= 'a' && c <= 'z');
}

static inline int is_ascii_digit(int c) {
    return c >= '0' && c <= '9';
}

static inline int is_eat_after(int tok) {
    switch (tok) {
        case '+': case '-': case '*': case '/': case '^':
        case '?': case '!': case '=': case ':': case '~': case '$': case '@':
        case LT_TOK: case LE_TOK: case GE_TOK: case GT_TOK:
        case EQ_TOK: case NE_TOK:
        case OR_TOK: case AND_TOK: case OR2_TOK: case AND2_TOK:
        case PIPE_TOK: case PIPEBIND_TOK: case SPECIAL_TOK:
        case FUNCTION_TOK: case WHILE_TOK: case REPEAT_TOK:
        case FOR_TOK: case IN_TOK:
        case LEFT_ASSIGN: case RIGHT_ASSIGN: case EQ_ASSIGN:
            return 1;
        default:
            return 0;
    }
}

static int lex_skip_space(Parser *p) {
    for (;;) {
        int c = p_getc(p);
        if (c == ' ' || c == '\t' || c == '\f') continue;
        if (c >= 0x80 || c == 0) {
            p->bail = 1;
            return R_EOF;
        }
        return c;
    }
}

static int lex_skip_comment(Parser *p, int at_col1) {
    if (at_col1) {
        /* Bail on #line directive so Python handles it */
        int c1 = p_getc(p);
        if (c1 == 'l') {
            int c2 = p_getc(p);
            int c3 = p_getc(p);
            int c4 = p_getc(p);
            if (c2 == 'i' && c3 == 'n' && c4 == 'e') {
                p->bail = 1;
                return R_EOF;
            }
            if (c4 == '\n' || c4 == R_EOF) return c4;
            if (c3 == '\n' || c3 == R_EOF) return c3;
            if (c2 == '\n' || c2 == R_EOF) return c2;
        } else if (c1 == '\n' || c1 == R_EOF) {
            return c1;
        }
    }
    int c;
    for (;;) {
        c = p_getc(p);
        if (c == '\n' || c == R_EOF) return c;
    }
}

static int lex_number(Parser *p, int c) {
    int seendot = (c == '.') ? 1 : 0;
    int seenexp = 0;
    int last = c;
    int count = 1;
    for (;;) {
        c = p_getc(p);
        if (!(is_ascii_digit(c) || c == '.' || c == 'e' || c == 'E' ||
              c == 'x' || c == 'X' || c == 'L')) {
            break;
        }
        count++;
        if (c == 'L') {
            break;
        }
        if (c == 'x' || c == 'X') {
            /* Hex literals: uncommon, delegate to Python */
            p->bail = 1;
            return ERROR_TOK;
        }
        if (c == 'e' || c == 'E') {
            if (seenexp) break;
            seenexp = 1;
            seendot = (seendot == 1) ? 1 : 2;
            c = p_getc(p);
            if (!is_ascii_digit(c) && c != '+' && c != '-') {
                p->bail = 1;
                return ERROR_TOK;
            }
            if (c == '+' || c == '-') {
                c = p_getc(p);
                if (!is_ascii_digit(c)) {
                    p->bail = 1;
                    return ERROR_TOK;
                }
            }
        }
        if (c == '.') {
            if (seendot) break;
            seendot = 1;
        }
        last = c;
        (void)last;
        (void)count;
    }
    if (c != 'i' && c != 'L') {
        p_ungetc(p, c);
    }
    p->yylval.kind = VK_NONE;
    return NUM_CONST;
}

/* Read a UTF-8 sequence starting with lead byte c >= 0x80.
 * Returns 0 on valid non-bidi UTF-8, -1 on invalid UTF-8 / EOF / bidi control char. */
static int consume_utf8_no_bidi(Parser *p, int c) {
    uint32_t cp;
    int need;
    if ((c & 0xE0) == 0xC0) {
        cp = (uint32_t)(c & 0x1F);
        need = 1;
        if (cp < 2) return -1; /* overlong */
    } else if ((c & 0xF0) == 0xE0) {
        cp = (uint32_t)(c & 0x0F);
        need = 2;
    } else if ((c & 0xF8) == 0xF0) {
        cp = (uint32_t)(c & 0x07);
        need = 3;
    } else {
        return -1;
    }
    for (int i = 0; i < need; i++) {
        int b = p_getc(p);
        if (b == R_EOF || (b & 0xC0) != 0x80) return -1;
        cp = (cp << 6) | (uint32_t)(b & 0x3F);
    }
    if ((need == 2 && cp < 0x800) || (need == 3 && (cp < 0x10000 || cp > 0x10FFFF))) return -1;
    if (cp >= 0xD800 && cp <= 0xDFFF) return -1; /* surrogates */
    /* R rejects bidi formatting characters U+202A..202E and U+2066..2069 */
    if ((cp >= 0x202A && cp <= 0x202E) || (cp >= 0x2066 && cp <= 0x2069)) return -1;
    return 0;
}

static inline int hexval(int c) {
    if (c >= '0' && c <= '9') return c - '0';
    if (c >= 'A' && c <= 'F') return c - 'A' + 10;
    if (c >= 'a' && c <= 'f') return c - 'a' + 10;
    return -1;
}

static int lex_string(Parser *p, int quote, int for_symbol) {
    /* For backtick symbols with no escapes, record slice in data for formal checks */
    size_t start_pos = p->pos - (size_t)p->pb_len;
    int clean_slice = for_symbol;
    int oct_or_hex = 0;
    int use_wcs = 0;
    size_t nchars = 0;
    for (;;) {
        int c = p_getc(p);
        if (c == R_EOF || c == quote) {
            if (c == R_EOF) {
                p->bail = 1;
                return INCOMPLETE_STR;
            }
            break;
        }
        if (c == 0) {
            p->bail = 1;
            return ERROR_TOK;
        }
        if (c >= 0x80) {
            if (for_symbol || consume_utf8_no_bidi(p, c) < 0) {
                p->bail = 1;
                return ERROR_TOK;
            }
            nchars++;
            continue;
        }
        if (c == '\n') {
            clean_slice = 0;
            nchars++;
            continue;
        }
        if (c == '\\') {
            clean_slice = 0;
            c = p_getc(p);
            if (c == R_EOF) {
                p->bail = 1;
                return INCOMPLETE_STR;
            }
            if (c == 'x') {
                uint32_t val = 0;
                int got = 0;
                for (int i = 0; i < 2; i++) {
                    int h = p_getc(p);
                    if (h == R_EOF) { p->bail = 1; return INCOMPLETE_STR; }
                    int hv = hexval(h);
                    if (hv < 0) {
                        p_ungetc(p, h);
                        break;
                    }
                    val = (val << 4) | (uint32_t)hv;
                    got++;
                }
                if (got == 0 || val == 0) { p->bail = 1; return ERROR_TOK; }
                oct_or_hex = 1;
                nchars++;
                continue;
            }
            if (c == 'u' || c == 'U') {
                if (for_symbol) { p->bail = 1; return ERROR_TOK; }
                int big = (c == 'U');
                int ndig = big ? 8 : 4;
                int delim = 0;
                int nxt = p_getc(p);
                if (nxt == R_EOF) { p->bail = 1; return INCOMPLETE_STR; }
                if (nxt == '{') delim = 1;
                else p_ungetc(p, nxt);
                uint32_t val = 0;
                int got = 0;
                for (int i = 0; i < ndig; i++) {
                    int h = p_getc(p);
                    if (h == R_EOF) { p->bail = 1; return INCOMPLETE_STR; }
                    int hv = hexval(h);
                    if (hv < 0) {
                        p_ungetc(p, h);
                        break;
                    }
                    val = (val << 4) | (uint32_t)hv;
                    got++;
                }
                if (got == 0) { p->bail = 1; return ERROR_TOK; }
                if (delim) {
                    int close = p_getc(p);
                    if (close == R_EOF) { p->bail = 1; return INCOMPLETE_STR; }
                    if (close != '}') { p->bail = 1; return ERROR_TOK; }
                }
                if (val == 0 || (big && val > 0x10FFFF)) { p->bail = 1; return ERROR_TOK; }
                use_wcs = 1;
                nchars++;
                continue;
            }
            switch (c) {
                case 'a': case 'b': case 'f': case 'n': case 'r':
                case 't': case 'v': case '\\': case '"': case '\'':
                case '`': case ' ': case '\n':
                    nchars++;
                    continue;
                default:
                    /* octal or invalid escape -> Python */
                    p->bail = 1;
                    return ERROR_TOK;
            }
        }
        nchars++;
    }
    if (for_symbol) {
        if (nchars == 0) {
            p->bail = 1;
            return ERROR_TOK;
        }
        p->yylval.kind = VK_SYM_SPECIAL;
        size_t end_pos = p->pos - (size_t)p->pb_len;
        if (clean_slice && end_pos > start_pos && end_pos <= p->n) {
            p->yylval.a = (uint32_t)start_pos;
            p->yylval.b = (uint32_t)(end_pos - 1 - start_pos);
        } else {
            p->yylval.a = 0;
            p->yylval.b = ESCAPED_SYM_LEN;
        }
        return SYMBOL;
    }
    if (use_wcs && oct_or_hex) {
        p->bail = 1;
        return ERROR_TOK;
    }
    p->yylval.kind = VK_NONE;
    return STR_CONST;
}

static int lex_raw_string(Parser *p, int quote) {
    int ndash = 0;
    while (p_nextchar(p, '-')) ndash++;
    int c = p_getc(p);
    int delim;
    if (c == '(') delim = ')';
    else if (c == '[') delim = ']';
    else if (c == '{') delim = '}';
    else if (c == '|') delim = '|';
    else {
        p->bail = 1;
        return ERROR_TOK;
    }
    for (;;) {
        c = p_getc(p);
        if (c == R_EOF) {
            p->bail = 1;
            return INCOMPLETE_STR;
        }
        if (c == 0) {
            p->bail = 1;
            return ERROR_TOK;
        }
        if (c == delim) {
            int nd = 0;
            while (nd < ndash && p_nextchar(p, '-')) nd++;
            if (nd == ndash && p_nextchar(p, quote)) {
                p->yylval.kind = VK_NONE;
                return STR_CONST;
            }
            continue;
        }
        if (c >= 0x80) {
            if (consume_utf8_no_bidi(p, c) < 0) {
                p->bail = 1;
                return ERROR_TOK;
            }
        }
    }
}

static int lex_special(Parser *p) {
    for (;;) {
        int c = p_getc(p);
        if (c == R_EOF || c == '%') break;
        if (c == '\n' || c >= 0x80 || c == 0) {
            p->bail = 1;
            return ERROR_TOK;
        }
    }
    p->yylval.kind = VK_NONE;
    return SPECIAL_TOK;
}

static int keyword_token(const uint8_t *s, size_t len) {
    switch (len) {
        case 2:
            if (s[0] == 'i' && s[1] == 'f') return IF_TOK;
            if (s[0] == 'i' && s[1] == 'n') return IN_TOK;
            if (s[0] == 'N' && s[1] == 'A') return NUM_CONST;
            return 0;
        case 3:
            if (memcmp(s, "for", 3) == 0) return FOR_TOK;
            if (memcmp(s, "Inf", 3) == 0) return NUM_CONST;
            if (memcmp(s, "NaN", 3) == 0) return NUM_CONST;
            if (memcmp(s, "...", 3) == 0) return SYMBOL;
            return 0;
        case 4:
            if (memcmp(s, "NULL", 4) == 0) return NULL_CONST;
            if (memcmp(s, "TRUE", 4) == 0) return NUM_CONST;
            if (memcmp(s, "else", 4) == 0) return ELSE_TOK;
            if (memcmp(s, "next", 4) == 0) return NEXT_TOK;
            return 0;
        case 5:
            if (memcmp(s, "FALSE", 5) == 0) return NUM_CONST;
            if (memcmp(s, "while", 5) == 0) return WHILE_TOK;
            if (memcmp(s, "break", 5) == 0) return BREAK_TOK;
            return 0;
        case 6:
            if (memcmp(s, "repeat", 6) == 0) return REPEAT_TOK;
            return 0;
        case 8:
            if (memcmp(s, "function", 8) == 0) return FUNCTION_TOK;
            if (memcmp(s, "NA_real_", 8) == 0) return NUM_CONST;
            return 0;
        case 11:
            if (memcmp(s, "NA_integer_", 11) == 0) return NUM_CONST;
            if (memcmp(s, "NA_complex_", 11) == 0) return NUM_CONST;
            return 0;
        case 13:
            if (memcmp(s, "NA_character_", 13) == 0) return NUM_CONST;
            return 0;
        default:
            return 0;
    }
}

static int lex_symbol(Parser *p, int first_c) {
    /* Record offset in data (accounting for lookahead bytes in pushback buffer) */
    uint8_t stack_buf[64];
    size_t start_pos = (p->pos >= (size_t)(p->pb_len + 1)) ? (p->pos - (size_t)p->pb_len - 1) : SIZE_MAX;
    size_t len = 1;
    stack_buf[0] = (uint8_t)first_c;

    for (;;) {
        int c = p_getc(p);
        if (c == R_EOF) {
            p_ungetc(p, c);
            break;
        }
        if (c >= 0x80) {
            /* Non-ASCII identifier byte -> Python */
            p->bail = 1;
            return ERROR_TOK;
        }
        if (is_ascii_alpha(c) || is_ascii_digit(c) || c == '.' || c == '_') {
            if (len < sizeof(stack_buf)) stack_buf[len] = (uint8_t)c;
            len++;
            continue;
        }
        p_ungetc(p, c);
        break;
    }

    const uint8_t *sym_ptr;
    uint32_t sym_off = 0;
    uint32_t sym_len = (uint32_t)len;
    if (start_pos != SIZE_MAX && start_pos + len <= p->n && p->data[start_pos] == (uint8_t)first_c) {
        sym_ptr = p->data + start_pos;
        sym_off = (uint32_t)start_pos;
    } else if (len <= sizeof(stack_buf)) {
        sym_ptr = stack_buf;
        sym_len = ESCAPED_SYM_LEN;
    } else {
        p->bail = 1;
        return ERROR_TOK;
    }

    int kw = keyword_token(sym_ptr, len);
    if (kw != 0) {
        if (kw == SYMBOL) {
            /* "..." */
            p->yylval.kind = VK_SYM;
            p->yylval.a = sym_off;
            p->yylval.b = sym_len;
        } else {
            p->yylval.kind = VK_NONE;
        }
        return kw;
    }
    /* 'return' is a SYMBOL token but rejected on RHS of |> */
    if (len == 6 && memcmp(sym_ptr, "return", 6) == 0) {
        p->yylval.kind = VK_SYM_SPECIAL;
    } else {
        p->yylval.kind = VK_SYM;
    }
    p->yylval.a = sym_off;
    p->yylval.b = sym_len;
    return SYMBOL;
}

static int lex_compound(Parser *p, int c) {
    p->yylval.kind = VK_NONE;
    switch (c) {
        case '<':
            if (p_nextchar(p, '=')) return LE_TOK;
            if (p_nextchar(p, '-')) return LEFT_ASSIGN;
            if (p_nextchar(p, '<')) {
                if (p_nextchar(p, '-')) return LEFT_ASSIGN;
                p->bail = 1;
                return ERROR_TOK;
            }
            return LT_TOK;
        case '-':
            if (p_nextchar(p, '>')) {
                (void)p_nextchar(p, '>');
                return RIGHT_ASSIGN;
            }
            return '-';
        case '>':
            if (p_nextchar(p, '=')) return GE_TOK;
            return GT_TOK;
        case '!':
            if (p_nextchar(p, '=')) return NE_TOK;
            return '!';
        case '=':
            if (p_nextchar(p, '=')) return EQ_TOK;
            if (p_nextchar(p, '>')) {
                p->bail = 1;
                return PIPEBIND_TOK;
            }
            return EQ_ASSIGN;
        case ':':
            if (p_nextchar(p, ':')) {
                if (p_nextchar(p, ':')) return NS_GET_INT;
                return NS_GET;
            }
            if (p_nextchar(p, '=')) return LEFT_ASSIGN;
            return ':';
        case '&':
            if (p_nextchar(p, '&')) return AND2_TOK;
            return AND_TOK;
        case '|':
            if (p_nextchar(p, '|')) return OR2_TOK;
            if (p_nextchar(p, '>')) return PIPE_TOK;
            return OR_TOK;
        case '{': case '(': case '?':
        case '}': case ')': case ']':
        case '+': case '/': case '^': case '~': case '$': case '@': case '\\':
        case '\n': case ',': case ';':
            return c;
        case '[':
            if (p_nextchar(p, '[')) return LBB;
            return '[';
        case '*':
            if (p_nextchar(p, '*')) return '^';
            return '*';
        default:
            p->bail = 1;
            return ERROR_TOK;
    }
}

static int lex_token(Parser *p) {
    if (p->saved_token) {
        int tok = p->saved_token;
        p->yylval = p->saved_val;
        p->saved_token = 0;
        return tok;
    }
    p->yylval.kind = VK_NONE;
    p->yylval.has_ph = 0;
    p->yylval.a = 0;
    p->yylval.b = 0;
    int c = lex_skip_space(p);
    if (p->bail) return ERROR_TOK;
    if (c == '#') {
        int at_col1 = p->prev_col_zero[p->prev_pos];
        c = lex_skip_comment(p, at_col1);
        if (p->bail) return ERROR_TOK;
    }
    if (c == R_EOF) return END_OF_INPUT;
    if (c == '.' && p_typeofnext(p) >= 2) {
        return lex_symbol(p, c);
    }
    if (c == '.' || is_ascii_digit(c)) {
        return lex_number(p, c);
    }
    if (c == 'r' || c == 'R') {
        if (p_nextchar(p, '"')) {
            return lex_raw_string(p, '"');
        }
        if (p_nextchar(p, '\'')) {
            return lex_raw_string(p, '\'');
        }
        return lex_symbol(p, c);
    }
    if (c == '"' || c == '\'') {
        return lex_string(p, c, 0);
    }
    if (c == '%') {
        return lex_special(p);
    }
    if (c == '`') {
        return lex_string(p, c, 1);
    }
    if (c == '_') {
        p->yylval.kind = VK_PH;
        p->yylval.has_ph = 1;
        p->yylval.a = 0;
        p->yylval.b = 0;
        return PLACEHOLDER_TOK;
    }
    if (is_ascii_alpha(c)) {
        return lex_symbol(p, c);
    }
    return lex_compound(p, c);
}

static inline void p_ifpop(Parser *p) {
    if (p->ctx_len > 0 && p->ctx[p->ctx_len - 1] == 'i') {
        p->ctx_len--;
    }
}

static inline void p_pop_ctx(Parser *p) {
    if (p->ctx_len > 1) {
        p->ctx_len--;
    } else {
        p->ctx[0] = '\0';
    }
}

static int lex_yylex(Parser *p) {
    int tok;
    for (;;) {
        tok = lex_token(p);
        if (p->bail) return ERROR_TOK;
        if (tok == '\n') {
            char top = p->ctx[p->ctx_len - 1];
            if (p->eat_lines || top == '[' || top == '(') {
                continue;
            }
            if (top == 'i') {
                while (tok == '\n') {
                    tok = lex_token(p);
                    if (p->bail) return ERROR_TOK;
                }
                if (tok == '}' || tok == ')' || tok == ']') {
                    while (p->ctx_len > 0 && p->ctx[p->ctx_len - 1] == 'i') p_ifpop(p);
                    p_pop_ctx(p);
                    return tok;
                }
                if (tok == ',') {
                    p_ifpop(p);
                    return tok;
                }
                if (tok == ELSE_TOK) {
                    p->eat_lines = 1;
                    p_ifpop(p);
                    return ELSE_TOK;
                }
                p_ifpop(p);
                p->saved_token = tok;
                p->saved_val = p->yylval;
                return '\n';
            }
            return '\n';
        }
        break;
    }

    if (is_eat_after(tok)) {
        p->eat_lines = 1;
    } else if (tok == IF_TOK) {
        char top = p->ctx[p->ctx_len - 1];
        if (top == '{' || top == '[' || top == '(' || top == 'i') {
            if (p->ctx_len >= MAX_CTX) { p->bail = 1; return ERROR_TOK; }
            p->ctx[p->ctx_len++] = 'i';
        }
        p->eat_lines = 1;
    } else if (tok == ELSE_TOK) {
        p_ifpop(p);
        p->eat_lines = 1;
    } else if (tok == ';' || tok == ',') {
        p_ifpop(p);
    } else if (tok == SYMBOL || tok == PLACEHOLDER_TOK || tok == STR_CONST ||
               tok == NUM_CONST || tok == NULL_CONST || tok == NEXT_TOK || tok == BREAK_TOK) {
        p->eat_lines = 0;
    } else if (tok == LBB) {
        if (p->ctx_len + 2 > MAX_CTX) { p->bail = 1; return ERROR_TOK; }
        p->ctx[p->ctx_len++] = '[';
        p->ctx[p->ctx_len++] = '[';
    } else if (tok == '[' || tok == '(') {
        if (p->ctx_len >= MAX_CTX) { p->bail = 1; return ERROR_TOK; }
        p->ctx[p->ctx_len++] = (char)tok;
    } else if (tok == '{') {
        if (p->ctx_len >= MAX_CTX) { p->bail = 1; return ERROR_TOK; }
        p->ctx[p->ctx_len++] = '{';
        p->eat_lines = 1;
    } else if (tok == ']' || tok == ')') {
        while (p->ctx_len > 0 && p->ctx[p->ctx_len - 1] == 'i') p_ifpop(p);
        p_pop_ctx(p);
        p->eat_lines = 0;
    } else if (tok == '}') {
        while (p->ctx_len > 0 && p->ctx[p->ctx_len - 1] == 'i') p_ifpop(p);
        p_pop_ctx(p);
    }
    return tok;
}

static void parse_init(Parser *p) {
    p->ctx[0] = ' ';
    p->ctx_len = 1;
    p->saved_token = 0;
    p->eat_lines = 0;
    p->pb_len = 0;
    p->formal_top = 0;
}

/* Returns: 0 = EOF, 1 = expr/empty parsed ok, -1 = bail/error */
static int parse_one(Parser *p) {
    int32_t states[MAX_STACK];
    Val vals[MAX_STACK];
    int sp = 0;
    states[0] = 0;
    vals[0].kind = VK_NONE;
    vals[0].has_ph = 0;
    vals[0].a = 0;
    vals[0].b = 0;

    int yychar = YYEMPTY;

    for (;;) {
        int32_t state = states[sp];
        if (state == T.yyfinal) return -1;

        int32_t yyn = T.yypact[state];
        int32_t rule = 0;
        int do_reduce = 0;

        if (yyn != T.yypact_ninf) {
            if (yychar == YYEMPTY) {
                yychar = lex_yylex(p);
                if (p->bail) return -1;
            }
            int32_t yytoken;
            if (yychar <= YYEOF) {
                yychar = YYEOF;
                yytoken = 0;
            } else if (yychar == YYERROR_TOK) {
                yytoken = SYM_YYERROR;
            } else if (yychar >= 0 && yychar <= T.yymaxutok) {
                yytoken = T.yytranslate[yychar];
            } else {
                yytoken = SYM_YYUNDEF;
            }
            int32_t idx = yyn + yytoken;
            if (idx >= 0 && idx <= T.yylast && T.yycheck[idx] == yytoken) {
                int32_t act = T.yytable[idx];
                if (act <= 0) {
                    if (act == T.yytable_ninf) return -1;
                    rule = -act;
                    do_reduce = 1;
                } else {
                    if (sp + 1 >= MAX_STACK) return -1;
                    sp++;
                    states[sp] = act;
                    vals[sp] = p->yylval;
                    yychar = YYEMPTY;
                    continue;
                }
            }
        }
        if (!do_reduce) {
            rule = T.yydefact[state];
            if (rule == 0) return -1;
        }

        int32_t length = T.yyr2[rule];
        Val *rhs = &vals[sp - length + 1];
        uint8_t any_ph = 0;
        for (int32_t k = 0; k < length; k++) {
            any_ph |= rhs[k].has_ph;
        }
        Val res = {VK_NONE, any_ph, 0, 0};

        switch (rule) {
            case 2:
                return 0;  /* END_OF_INPUT */
            case 3:
                return 1;  /* empty */
            case 4:
            case 5:
                if (rhs[0].has_ph) return -1; /* unconsumed pipe placeholder -> Python */
                return 1;  /* expr\n / expr; */
            case 6:
                return -1; /* syntax error recovery */
            case 7: case 10: case 12: case 13: case 14: case 15: case 16:
                res = rhs[0];
                break;
            case 17:
                p->eat_lines = 0;
                break;
            case 42:
                /* lhs |> rhs: valid iff lhs has no placeholder and rhs is a supported call */
                if (rhs[0].has_ph) return -1;
                if (rhs[2].kind != VK_CALL_OK && rhs[2].kind != VK_CALL_PH) return -1;
                res.kind = VK_CALL_OK;
                res.has_ph = 0; /* any placeholder in rhs was consumed by |> */
                break;
            case 43:
                /* => disabled by default -> Python error */
                return -1;
            case 46:
            case 47:
                /* function '(' formlist ')' cr expr */
                if (rhs[2].kind == VK_FORMALS && rhs[2].a + rhs[2].b == p->formal_top) {
                    p->formal_top = rhs[2].a;
                }
                break;
            case 48:
                /* fun '(' sublist ')' */
                if (rhs[0].has_ph) return -1;
                if (rhs[0].kind == VK_SYM || rhs[0].kind == VK_NS_SYM) {
                    if (rhs[2].kind == VK_SUBLIST && rhs[2].a == 1) {
                        res.kind = VK_CALL_PH;
                        res.has_ph = 1;
                    } else if (!rhs[2].has_ph) {
                        res.kind = VK_CALL_OK;
                        res.has_ph = 0;
                    }
                }
                break;
            case 56: case 57: case 58: case 59: case 60: case 61:
            case 62: case 63: case 64: case 65: case 66: case 67:
                res.kind = VK_NS_SYM;
                break;
            case 70: case 71: case 72: case 94:
                p->eat_lines = 1;
                break;
            case 79:
                /* sublist -> sub */
                res.kind = VK_SUBLIST;
                if (rhs[0].kind == VK_SUB_PH) {
                    res.a = 1;
                    res.has_ph = 1;
                } else {
                    if (rhs[0].has_ph) return -1;
                    res.a = 0;
                    res.has_ph = 0;
                }
                break;
            case 80:
                /* sublist -> sublist cr ',' sub */
                if (rhs[0].kind != VK_SUBLIST) return -1;
                res.kind = VK_SUBLIST;
                if (rhs[3].kind == VK_SUB_PH) {
                    if (rhs[0].a >= 1) return -1; /* duplicate placeholder -> Python */
                    res.a = 1;
                    res.has_ph = 1;
                } else {
                    if (rhs[3].has_ph) return -1;
                    res.a = rhs[0].a;
                    res.has_ph = rhs[0].has_ph;
                }
                break;
            case 81:
                /* sub -> empty */
                res.kind = VK_NONE;
                res.has_ph = 0;
                break;
            case 82:
                /* sub -> expr (unnamed argument) */
                if (rhs[0].has_ph) return -1; /* unnamed placeholder -> Python */
                res.kind = VK_NONE;
                res.has_ph = 0;
                break;
            case 83: case 85: case 87:
                /* sub -> tag '=' (missing value) */
                res.kind = VK_NONE;
                res.has_ph = 0;
                break;
            case 84: case 86: case 88:
                /* sub -> tag '=' expr (named argument) */
                if (rhs[2].kind == VK_PH) {
                    res.kind = VK_SUB_PH;
                    res.has_ph = 1;
                } else if (rhs[2].has_ph) {
                    return -1; /* nested placeholder in named arg -> Python */
                } else {
                    res.kind = VK_NONE;
                    res.has_ph = 0;
                }
                break;
            case 89:
                /* empty formlist */
                res.kind = VK_FORMALS;
                res.a = p->formal_top;
                res.b = 0;
                break;
            case 90:
            case 91:
                /* formlist -> SYMBOL | SYMBOL '=' expr */
                if (rhs[0].b == ESCAPED_SYM_LEN || p->formal_top >= MAX_FORMALS) return -1;
                res.kind = VK_FORMALS;
                res.a = p->formal_top;
                res.b = 1;
                p->formal_off[p->formal_top] = rhs[0].a;
                p->formal_len[p->formal_top] = rhs[0].b;
                p->formal_top++;
                break;
            case 92:
            case 93: {
                /* formlist -> formlist ',' SYMBOL | formlist ',' SYMBOL '=' expr */
                if (rhs[0].kind != VK_FORMALS || rhs[0].b == 0) return -1;
                if (rhs[2].b == ESCAPED_SYM_LEN) return -1;
                if (rhs[0].a + rhs[0].b != p->formal_top || p->formal_top >= MAX_FORMALS) {
                    /* nested function in formal default or too many formals -> Python */
                    return -1;
                }
                uint32_t start = rhs[0].a;
                uint32_t count = rhs[0].b;
                uint32_t noff = rhs[2].a;
                uint32_t nlen = rhs[2].b;
                for (uint32_t k = 0; k < count; k++) {
                    if (p->formal_len[start + k] == nlen &&
                        memcmp(p->data + p->formal_off[start + k], p->data + noff, nlen) == 0) {
                        /* repeated formal argument -> Python raises exact message */
                        return -1;
                    }
                }
                p->formal_off[p->formal_top] = noff;
                p->formal_len[p->formal_top] = nlen;
                p->formal_top++;
                res.kind = VK_FORMALS;
                res.a = start;
                res.b = count + 1;
                break;
            }
            default:
                break;
        }

        sp -= length;
        int32_t lhs = T.yyr1[rule] - T.yyntokens;
        int32_t top = states[sp];
        int32_t gidx = T.yypgoto[lhs] + top;
        int32_t new_state;
        if (gidx >= 0 && gidx <= T.yylast && T.yycheck[gidx] == top) {
            new_state = T.yytable[gidx];
        } else {
            new_state = T.yydefgoto[lhs];
        }
        if (sp + 1 >= MAX_STACK) return -1;
        sp++;
        states[sp] = new_state;
        vals[sp] = res;
    }
}

static int load_int_seq(PyObject *seq, int32_t **out_buf, Py_ssize_t *out_len) {
    Py_ssize_t n = PySequence_Size(seq);
    if (n < 0) return -1;
    int32_t *buf = (int32_t *)malloc((size_t)(n > 0 ? n : 1) * sizeof(int32_t));
    if (!buf) {
        PyErr_NoMemory();
        return -1;
    }
    for (Py_ssize_t i = 0; i < n; i++) {
        PyObject *item = PySequence_GetItem(seq, i);
        if (!item) {
            free(buf);
            return -1;
        }
        long v = PyLong_AsLong(item);
        Py_DECREF(item);
        if (v == -1 && PyErr_Occurred()) {
            free(buf);
            return -1;
        }
        buf[i] = (int32_t)v;
    }
    free(*out_buf);
    *out_buf = buf;
    *out_len = n;
    return 0;
}

static PyObject *py_setup(PyObject *self, PyObject *args) {
    (void)self;
    PyObject *o_tr, *o_pact, *o_defact, *o_pgoto, *o_defgoto;
    PyObject *o_table, *o_check, *o_r1, *o_r2;
    int yyfinal, yylast, yyntokens, yymaxutok, yypact_ninf, yytable_ninf;

    if (!PyArg_ParseTuple(
            args, "OOOOOOOOOiiiiii",
            &o_tr, &o_pact, &o_defact, &o_pgoto, &o_defgoto,
            &o_table, &o_check, &o_r1, &o_r2,
            &yyfinal, &yylast, &yyntokens, &yymaxutok, &yypact_ninf, &yytable_ninf)) {
        return NULL;
    }
    if (load_int_seq(o_tr, &T.yytranslate, &T.yytranslate_len) < 0 ||
        load_int_seq(o_pact, &T.yypact, &T.yypact_len) < 0 ||
        load_int_seq(o_defact, &T.yydefact, &T.yydefact_len) < 0 ||
        load_int_seq(o_pgoto, &T.yypgoto, &T.yypgoto_len) < 0 ||
        load_int_seq(o_defgoto, &T.yydefgoto, &T.yydefgoto_len) < 0 ||
        load_int_seq(o_table, &T.yytable, &T.yytable_len) < 0 ||
        load_int_seq(o_check, &T.yycheck, &T.yycheck_len) < 0 ||
        load_int_seq(o_r1, &T.yyr1, &T.yyr1_len) < 0 ||
        load_int_seq(o_r2, &T.yyr2, &T.yyr2_len) < 0) {
        return NULL;
    }
    T.yyfinal = yyfinal;
    T.yylast = yylast;
    T.yyntokens = yyntokens;
    T.yymaxutok = yymaxutok;
    T.yypact_ninf = yypact_ninf;
    T.yytable_ninf = yytable_ninf;
    T.loaded = 1;
    Py_RETURN_NONE;
}

static PyObject *py_is_valid(PyObject *self, PyObject *arg) {
    (void)self;
    if (!T.loaded) {
        PyErr_SetString(PyExc_RuntimeError, "_rparse_c.setup() was not called");
        return NULL;
    }
    if (!PyBytes_Check(arg)) {
        PyErr_SetString(PyExc_TypeError, "expected bytes");
        return NULL;
    }
    char *raw = NULL;
    Py_ssize_t len = 0;
    if (PyBytes_AsStringAndSize(arg, &raw, &len) < 0) {
        return NULL;
    }
    if (len == 0) {
        return PyLong_FromLong(1);
    }

    int ok = 1;
    Py_BEGIN_ALLOW_THREADS
    Parser p;
    memset(&p, 0, sizeof(p));
    p.data = (const uint8_t *)raw;
    p.n = (size_t)len;
    p.col_zero = 1;
    for (;;) {
        parse_init(&p);
        int st = parse_one(&p);
        if (st == 0) {
            ok = 1;
            break;
        }
        if (st < 0) {
            ok = 0;
            break;
        }
    }
    Py_END_ALLOW_THREADS
    return PyLong_FromLong(ok);
}

static PyMethodDef Methods[] = {
    {"setup", py_setup, METH_VARARGS, "Load bison LALR tables into the C validator."},
    {"is_valid", py_is_valid, METH_O, "Return 1 if bytes are definitely valid R, 0 to fall back."},
    {NULL, NULL, 0, NULL},
};

static struct PyModuleDef Module = {
    PyModuleDef_HEAD_INIT,
    "_rparse_c",
    "Fast C syntax validator for R 4.5.3.",
    -1,
    Methods,
};

PyMODINIT_FUNC PyInit__rparse_c(void) {
    return PyModule_Create(&Module);
}
