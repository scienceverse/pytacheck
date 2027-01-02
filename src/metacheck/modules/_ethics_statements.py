"""Which sentences are an ethics statement, and of what kind? (port of ``R/ethics-statements.R``).

ethics_check looks for a statement in every sentence of a paper. Metacheck tried the patterns on the
sentences of 51,081 journal articles from 34 collections (December 2026). There, articles without a
statement often had one the earlier search did not know (a committee with another name, the approval
of a ministry or a university, a permit, the law on animal experiments), and some sentences were
taken for a statement because of an abbreviation (the grant "ANR-10-LABX-0087 IEC", intestinal
epithelial cells) or the editorial board of the journal "Animal Cognition".

The kinds, from strongest to weakest:

* approval: an ethics committee (of any name) approved or reviewed the study;
* not_needed: no approval was needed, the study was exempt, or the paper says that it had no people
  or animals;
* permit: another authority approved the study, or a permit or licence;
* rules: the study followed ethical rules, or the law on animal research.

A pattern for rules or for the approval of another authority also fits sentences that discuss
ethics, so these must be about a study: they name what was done ("the study", "all procedures",
"participants were treated"). Under a heading about ethics, shorter sentences count too ("Not
applicable.", "This study was approved by MIT.").

Of 2,013 of these articles in English that had not been used to write the patterns, language-model
readers found a statement in 1,112; the search found 1,083 of them (97%; the earlier search: 93%),
and found one in 24 of the 901 articles without (earlier: 16).
"""

from __future__ import annotations

from collections.abc import Sequence

import numpy as np

from metacheck._r.regex import strsplit
from metacheck.modules._patterns import fill
from metacheck.modules._sentences import Sentences

__all__ = ["KINDS", "NOT_A_STATEMENT", "ethics_kind"]

#: the kinds, the strongest first
KINDS = ("approval", "not_needed", "permit", "rules")

_BODY = "(?:committees?|boards?|panels?|commissions?|councils?|sub-?committees?)"
_STUDY = (
    r"\b(?:(?:stud(?:y|ies)|collect\w*|locations?|species|(?:routine|clinical|anonymi[sz]ed"
    r"|patient)\s+data|protocols?|procedures?|experiments?|experimental|experimentation"
    r"|research|methods?|data\s+collection|trials?|project|fieldwork|field\s?work|sampling"
    r"|handling|captur\w+|trapping|sampled|investigations?|surveys?|interviews?|cadavers?"
    r"|cadaver\s+study|animals?|mice|rats|monkeys|birds|fish|participants|subjects|patients"
    r"|children|consent)\b)"
)
_INSTITUTION = (
    r"\b(?:universit\w+|institut\w+|department|minist\w+|college|hospital|council|committees?"
    r"|boards?|authorit\w+|agency|agencies|office|government\w*|regierungspr\w+|landes\w+"
    "|administration|zoo|school|faculty|commission|directorate|bureau|veterinary|services?"
    r"|regierung|cent(?:re|er)\s+for\s+research\s+data|sub-?committee|national\s+parks?|forest"
    r"|wildlife)\b"
)
_APPROVED = (
    r"\b(?:approv(?:ed|al)|authori[sz]ed|authori[sz]ation|licen[sc]ed|permitted|permission"
    r"|sanctioned|clearance|cleared|granted|endorsed)\b"
)
# what a committee did, or what was put before it; a committee can also be the topic of a sentence
# ("robots need the advice of clinical ethics committees")
_ACT = (
    r"\b(?:approv\w*|appro?u?v\w*|aprob\w*|aprov\w*|genehmig\w*|goedgekeurd|review(?:ed|ing)"
    r"|permi\w+|authori[sz]\w+|clear(?:ed|ance)|exempt\w*|waive\w*|grant\w*|accept\w*"
    r"|endors\w+|sanctioned|submitted|registered|obtained|given|received|issued|passed"
    r"|conducted\s+by|evaluated|assessed|examined|certif\w+|consent\w*|accord\w*|compl(?:y|ied"
    r"|ies|ian\w+)|adher\w+|follow\w*|guidelines?|regulations?|standards|under|protocols?"
    r"|procedures?|experiments?|stud(?:y|ies)|project|number|no|nr|ref\w*|code|id|participants"
    r"|subjects|vote|decision|opinion|requirements?|conform\w*)\b|\d{3,}"
    r"|^\W*(?:\S+\s+){0,9}\S+\W*$"
)
_PATTERNS: dict[str, tuple[str, ...]] = {
    "approval": (
        # a committee named after ethics, in either order, with words in between ("Ethical Review
        # Process Applications Panel", "Committee for Research Ethics")
        fill(
            r"\b(?:bio)?ethic(?:s|al)?\W+(?:[\w-]+\W+){0,4}?<body>\b",
            body=_BODY,
        ),
        (
            r"\bethics\s+(?:(?:and|&)\s+)?(?:[\w-]+\s+){0,3}?(?:offices?|services?|bod(?:y"
            r"|ies)|units?|authorit(?:y|ies)|agency)\b(?!\s+of\s+knowledge)"
        ),
        fill(
            r"\b<body>\s+(?:of|for|on)\s+(?:the\s+)?(?:[\w-]+\s+(?:and\s+"
            r"|&\s+)?){0,4}?(?:bio)?ethics?\b",
            body=_BODY,
        ),
        (
            r"\bethik-?kommission|\bcomit\S\s+(?:\S+\s+){0,3}?(?:d\S\s?|de\s+"
            r"|di\s+)\S?th?i(?:que|ca)\b|\bcomitato\s+etico|\bcommissione\s+etic[oa]"
            r"|\bcomit\S\s+de\s+protection\s+des\s+personnes|medisch[- ]ethische\s+toetsing"
        ),
        (
            r"\b(?:institut(?:e|es|ion|ions|ional)(?:'s)?|internal"
            r"|independent)\W+(?:[\w-]+\W+){0,3}?review\s+(?:boards?|committees?|panels?)\b"
            r"|\breview\s+boards?\b[^.]{0,30}\bapprov|\binstitutional\s+(?:ethic\w*"
            r"|human)\b[^.]{0,40}\b(?:committee|board)"
        ),
        r"\bIRBs?\b(?!-?\d{4,}\s*(?:robot|ABB))",
        # human subjects
        fill(
            r"\bhuman\s+(?:subjects?|research|participants?|investigations?|experiment\w*"
            r"|studies)\W+(?:[\w-]+\W+){0,4}?<body>\b",
            body=_BODY,
        ),
        (
            r"\b(?:committee|board|office|panel)\s+(?:for|of"
            r"|on)\s+(?:[\w-]+\s+){0,6}?(?:human\s+(?:subjects?|research|participants?|beings"
            r"|experiment\w*)|research\s+(?:subjects|participants|involving\s+human)"
            r"|humans\s+as\s+experimental)"
        ),
        (
            r"\bhuman\s+(?:subjects?|research|participants?)\s+protections?\b"
            r"|\bprotection\s+(?:of|for)\s+(?:the\s+)?(?:human\s+(?:subjects?|participants?)"
            "|(?:persons|people))"
        ),
        # animals
        (
            r"\banimals?\s+(?:commission|committee)\b"
            r"|\banimals?\s+(?:[\w-]+\s+){0,4}?(?:ethic\w*|care|use|welfare|experiment\w*"
            r"|research|studies|advisory|protection)\s+(?:[\w-]+\s+){0,4}?(?:committees?"
            r"|boards?|panels?|commissions?|bod(?:y|ies))\b|\b(?:committee|board|panel"
            r"|commission)\s+(?:on|for|of)\s+(?:the\s+)?(?:[\w-]+\s+){0,4}?animals?\b"
            r"|\bcare\s+and\s+use\s+committee"
        ),
        (
            r"\bIACUCs?\b|\bAWERB\b|\bA?CUC\b(?=[^.]{0,60}(?:approv|protocol))"
            r"|\bdierexperimentencommissie|\binstantie\s+voor\s+dierenwelzijn"
            r"|\btierversuchskommission|\btierschutzkommission"
        ),
        # abbreviations that also mean something else: only beside the words of an approval
        (
            r"(?-i:\b(?:IEC|H?REC|REB|ERB|DEC|METC|MREC|CPP|CEEA|IvD|IVD|TVK|TvK|CEP|NRES"
            r"|JEPeM)\b)[^.]{0,60}\b(?:ethic\w*|approv\w*|institutional|clear(?:ed|ance)"
            r"|reviewed)\b|\b(?:ethic\w*|approv\w*|institutional|clear(?:ed|ance)"
            r"|reviewed)\b[^.]{0,60}(?-i:\b(?:IEC|H?REC|REB|ERB|DEC|METC|MREC|CPP|CEEA|IvD|IVD"
            r"|TVK|TvK|CEP|NRES|JEPeM)\b)"
        ),
        # approval without the name of the committee
        (
            r"\b(?:passed|underwent|received|completed)\b[^.]{0,60}\bethic\w*\s+(?:review"
            r"|assessment)\b"
        ),
        (
            r"\b(?:bio)?ethic(?:s|al)?\s+(?:\w+\s+){0,2}?(?:approvals?|clearance|permission"
            r"|authori[sz]ation|consent\s+was|certificate|vote|votum|permits?)\b"
            r"|\bethically\s+(?:approved|reviewed|cleared)|\bethics?\s+(?:protocols?"
            r"|applications?|proposals?|reference|number|ref|code|id)\b"
        ),
        (
            r"\b(?:approv\w+|reviewed\s+(?:and\s+\w+\s+)?by|cleared|clearance|waived"
            r"|authori[sz]ed)\b[^.]{0,120}\b(?:bio)?ethic(?:s|al)?\b|\b(?:bio)?ethic(?:s"
            r"|al)\b[^.]{0,80}\b(?:approved|cleared|waived|granted)\b"
        ),
        (
            r"\bapproved\s+by\s+(?:the\s+|our\s+)?(?:local|institutional|independent|review"
            r"|research|internal|departmental)\b|\bapproved\s+(?:under|protocol"
            r"|as\s+protocol)\b[^.]{0,60}\d"
        ),
        # not in metacheck: the initials of a university can stand directly before the name
        r"\bapproved\s+by\s+(?:the\s+)?[a-z]{1,6}(?:IRB|IACUC)\b",
    ),
    "not_needed": (
        (
            r"\b(?:no|not|nor|without|neither|n't)\b[^.]{0,80}\b(?:requir\w*|need\w*|demand\w*"
            r"|necessary|mandatory|subject\s+to|applicable|sought"
            r"|obligatory)\b[^.]{0,80}\b(?:ethic\w*|IRB|institutional\s+review"
            r"|animal\s+(?:care|use|experiment\w*))\b"
        ),
        (
            r"\b(?:ethic\w*|IRB|institutional\s+review)\b[^.]{0,80}\b(?:not|n't|never"
            r"|un)\s?(?:\w+\s+){0,3}(?:requir\w*|need\w*|necessary|mandatory|applicable|sought"
            r"|obligatory|obtained|relevant|provided|requested)\b|\b(?:ethic\w*"
            r"|IRB)\s+(?:review|approval)\b(?:\s+\w+){0,2}\s+(?:(?:is|was|were|are"
            r"|been)\s+waived|(?:is|was)\s+inapplicable)\b|\b(?:not|n't)\s+(?:have|obtain|seek"
            r"|request)\s+(?:\w+\s+)?ethic\w*\s+(?:approval|review|clearance)"
        ),
        (
            r"\bno\s+(?:[\w-]+\s+){0,3}(?:ethic\w*|IRB)\s+(?:[\w-]+\s+){0,2}(?:approval|review"
            r"|permission|clearance|regulations?)\b"
        ),
        (
            r"\bexempt(?:ed|ion)?\b[^.]{0,80}\b(?:ethic\w*|IRB|review|human\s+(?:subjects"
            r"|research)|45\s+CFR)\b|\b(?:ethic\w*|IRB|review\s+board)\b[^.]{0,80}\bexempt\w*"
            r"|\bdeemed\s+(?:to\s+be\s+)?exempt\b|\b(?:ethic\w*)\s+(?:review\s+)?waiver"
        ),
        (
            r"\bno\s+ethics\b[^.]{0,40}\b(?:statement|approval|review)\b[^.]{0,20}\b(?:needed"
            r"|required|necessary)\b"
        ),
        # the study had no people or animals
        (
            r"\b(?:article|paper|manuscript|study|research|work|review|chapter|authors?"
            r"|we)\b[^.]{0,40}\b(?:not|n't|never)\s+(?:\w+\s+)?(?:contain|involve|include"
            r"|report|use|perform|conduct|carry\s+out)\w*\s+(?:\w+\s+){0,4}?(?:(?:studies"
            r"|research|experiments?|work|data)\s+(?:\w+\s+){0,3}?)?(?:humans?"
            r"|animals?)\b(?:\s+(?:or|and|nor)\b|\s+(?:participants?|subjects?|experiment\w*"
            r"|stud(?:y|ies)|research|data|material|tissue)|\s*[.;,]?\s*$)"
        ),
        (
            r"\b(?:no|neither)\s+(?:\w+\s+)?(?:humans?|animals?)\s*(?:\w+\s+)?(?:,|or|and|nor"
            r"|/)\s*(?:\w+\s+)?(?:humans?(?:/animals?)?|animals?)\b(?:\s+\w+){0,4}\s+(?:was"
            r"|were|has|have|is|are)\s+(?:been\s+)?(?:\w+\s+)?(?:involved|used|handled"
            "|included|performed|conducted|harmed|studied)"
        ),
    ),
    "permit": (
        fill(
            r"\b(?:approval|permission|authori[sz]ation|clearance|licen[cs]es?"
            r"|permits?)\b[^.]{0,80}\b(?:obtained|granted|received|given|issued"
            r"|provided)\b[^.]{0,120}?<institution>",
            institution=_INSTITUTION,
        ),
        fill(
            r"<approved>\s+by\s+(?:the\s+)?(?:[\w-]+\s+){0,5}?(?:universit\w+|institut\w+"
            r"|minist\w+|regierungspr\w+|data\s+protection\s+agency|health\s+service"
            r"|(?:social\s+science\s+)?data\s+services?|cent(?:re"
            r"|er)\s+for\s+research\s+data|regierung|sub-?committee)[^.]{0,200}\b(?:study"
            r"|protocol|experiment|procedure|research)\w*",
            approved=_APPROVED,
        ),
        (
            r"\b(?:permits?|licen[cs]es?|authori[sz]ation)\b[^.]{0,40}?(?:\b(?:nos?|nr"
            r"|numbers?|ref|id)\b\.?|#|№|:)(?:\s*[^.]{0,8}[A-Z0-9][\w/.-]*\d|\s*$)"
        ),
        (
            r"\bunder\s+(?:[\w-]+\s+){0,4}?(?:permits?|licen[cs]es?)\s+[A-Z0-9][\w/-]*\d"
            r"|\b(?:caught|captured|trapped|handled|ringed|banded|tagged|collected|sampled"
            r"|bled|performed|conducted|carried\s+out)\b[^.]{0,60}\bunder\s+(?:an?\s+"
            r"|the\s+)?(?:[\w-]+\s+)?(?:permits?|licen[cs]es?)\b"
        ),
        (
            r"\b(?:research|collecti(?:ons?|ng)|capture|trapping|ringing|banding|field\s?work"
            r"|field|sampling|scientific|handling|wildlife|project|personal)\s+(?:permits?"
            r"|licen[cs]es?)\b"
        ),
        (
            r"\b(?:under|with|had)\s+(?:the\s+)?(?:appropriate|necessary|relevant|required"
            r"|all)\s+(?:[\w-]+\s+){0,2}(?:permits?|permissions?|licen[cs]es?)\b"
            r"|\b(?:necessary|required|relevant|appropriate)\s+(?:permits?"
            r"|permissions?)\b[^.]{0,40}\bobtained"
        ),
        # "We thank the landowners for permission to work on their land"
        (
            r"\b(?:thank\w*|grateful|gave|given|grant\w*|obtain\w*|receiv\w*|had|with"
            r"|provid\w*)\b[^.]{0,200}\bper(?:missions?|mits?)\s+(?:to"
            r"|for)\s+(?:us\s+to\s+)?(?:work\s+(?:on|in|at|with)|conduct\w*|collect\w*"
            r"|carry\w*|captur\w*|catch\w*|study\w*|sampl\w*|undertak\w*|perform\w*|fieldwork"
            r"|field\s+work)|\bthank\w*\b[^.]{0,140}\bfor\s+(?:\w+\s+){0,3}?(?:permitting"
            r"|authori[sz]ing)\b[^.]{0,40}\b(?:study|research|work|sampling|collection|access)"
        ),
    ),
    "rules": (
        (
            r"\b(?:APA|psychological\s+association)(?:'s)?\s+(?:ethic\w*|code\b"
            r"|guidelines\s+(?:for|on)\s+(?:the\s+)?(?:ethic|treat|human))"
            r"|\bethics\s+for\s+(?:the\s+)?treatment\s+of|\bdeclaration\s+of\s+helsinki"
            r"|\bhelsinki\s+declaration|\bbelmont\s+report"
        ),
        # the law and the guidelines on animal research
        (
            r"\banimals?\s*[(\[]\s*scientific\s+procedures|2010/63|86/609"
            r"|\bhome\s+office\b[^.]{0,60}\b(?:licen[cs]e|regulations?|act|guidelines"
            r"|project)\b|\bguide\s+(?:for|to)\s+the\s+care\s+and\s+use"
            r"|\bcouncil\s+on\s+animal\s+care|\btierschutzgesetz|\bARRIVE\s+guidelines"
        ),
        (
            r"\b(?:accordance|complian\w+|compl(?:y|ied)|conform\w*|adher\w+|followed"
            r"|following|according\s+to|in\s+line|approved"
            r"|under)\b[^.]{0,120}\b(?:animal\s+(?:[\w-]+\s+){0,3}?(?:protocols?|permits?"
            "|authori[sz]ation|guidelines|regulations?|legislation|laws?|acts?|standards)"
            "|(?:guidelines|regulations?|laws?|legislation|standards|principles"
            r"|recommendations|rules)\s+(?:[\w-]+\s+){0,6}?(?:animals?|human\s+subjects"
            r"|human\s+participants|human\s+research|mammals|birds|fish(?:es)?))"
        ),
        (
            r"\b(?:guidelines|regulations?|laws?|legislation|standards"
            r"|principles)\s+(?:[\w-]+\s+){0,6}?(?:care|use|welfare|treatment"
            r"|handling)\s+(?:[\w-]+\s+){0,4}?(?:animals?"
            r"|human\s+subjects)\b[^.]{0,60}\b(?:were|was"
            r"|have\s+been)\s+(?:\w+\s+)?(?:followed|adhered|observed|respected|met)\b"
            r"|\b(?:accordance|complian\w+|compl(?:y|ied)|following"
            r"|according\s+to)\b[^.]{0,80}\bhuman\s+(?:subjects?"
            r"|participants?)\s+(?:\w+\s+)?(?:guidelines|protocols?|regulations?|policy"
            r"|policies|requirements)\b|\b(?:accordance|complian\w+|compl(?:y"
            r"|ied))\s+with\s+(?:the\s+)?(?:current\s+|local\s+|national\s+)?(?:APA"
            r"|American\s+Psychological\s+Association)(?:'s)?\s+(?:\w+\s+)?(?:guidelines"
            r"|standards)\b"
        ),
    ),
}
# the same, but only in a sentence that names what was done in a study
_PATTERNS_STUDY = {
    # "No specific permissions were required for these locations"
    "not_needed": (
        r"\bno\s+(?:[\w-]+\s+){0,4}?(?:permits?|permissions?|licen[cs]es?|authori[sz]ations?"
        r"|approvals?)\s+(?:[\w-]+\s+){0,4}?(?:(?:was|were|is|are)\s+)?(?:required|needed"
        r"|necessary)\b|(?<!\bwho\s)\b(?:(?:does|do|did)\s+not|n't)\s+(?:require"
        r"|need)\s+(?:[\w-]+\s+){0,3}?(?:permits?|permissions?|licen[cs]es?|authori[sz]ation"
        r"|approval)\b|\b(?:permits?|permissions?|licen[cs]es?|authori[sz]ation"
        r"|approval)\s+(?:was|were|is|are)\s+(?:therefore\s+|thus\s+)?not\s+(?:required|needed"
        r"|necessary)\b"
    ),
    "permit": fill(
        r"<approved>[^.]{0,40}\b(?:by|from|of|under)\b[^.]{0,120}?<institution>"
        r"|<institution>[^.]{0,40}?\s(?:has\s+|have\s+|had\s+)?(?:approved|authori[sz]ed"
        r"|permitted|licensed|cleared)\s+(?:the|this|our|all"
        r"|these)\s+(?:\w+\s+){0,2}?(?:stud(?:y|ies)|protocols?|research|project"
        r"|experiments?|procedures?|trial)\b",
        institution=_INSTITUTION,
        approved=_APPROVED,
    ),
    "rules": (
        r"\b(?:accordance|accordingly|complian\w+|compl(?:y|ies|ied)|conform\w*|adher\w+"
        r"|follow(?:ed|ing|s)?|according\s+to|in\s+line\s+with|consistent\s+with"
        r"|agreement\s+with|met|meets?|under)\b[^.]{0,120}\b(?:ethic(?:s"
        r"|al)?\W+(?:[\w-]+\W+){0,5}?(?:guidelines?|standards?|principles?|rules?|regulations?"
        "|requirements?|codes?|protocols?|practices?|conduct|procedures?|policies)"
        r"|code\s+of\s+(?:ethics|conduct)|(?:guidelines?|standards?|principles?|rules?"
        r"|codes?)\s+(?:of|for|on)\s+(?:[\w-]+\s+){0,4}?ethic\w*)"
        r"|\bethical\s+(?:[\w-]+\s+)?(?:guidelines?|standards?|principles?|rules?"
        r"|requirements?|considerations)\b[^.]{0,80}\b(?:was|were"
        r"|have\s+been)\s+(?:\w+\s+)?(?:followed|adhered|observed|respected|met|applied"
        r"|taken\s+into)"
    ),
}

# Not a statement, whatever else the sentence says: the editorial board, the committee on
# publication ethics, approval of the manuscript, of a drug or device, approval as a topic, a
# template line not filled in, and ethics as what the participants judged or read ("how ethical
# the company was", "they were reminded of the code of conduct", "staff are expected to ...")
NOT_A_STATEMENT = (
    r"\beditorial\s+(?:board|committee)|\bcommittee\s+(?:on|for)\s+publication\s+ethics\b"
    r"|\bpublication\s+ethics\s+(?:statement|polic)|(?-i:\bCOPE\b)|\b(?:FDA|EMA|USDA|EPA"
    r"|MHRA)[- ]?(?:approved|cleared|approval)\b"
    r"|\bapproved\s+(?:by\s+)?(?:the\s+)?(?:U\.?S\.?\s+)?(?:FDA|EMA|food\s+and\s+drug)"
    r"|marketing\s+authori[sz]ation|\bauthors?\b[^.]{0,80}\bapproved\b[^.]{0,60}\b(?:manuscript"
    r"|version|article|submission|publication)|\bapprov(?:ed|e"
    r"|al\s+of)\b[^.]{0,40}\b(?:final\s+(?:version|draft|manuscript|article)|the\s+manuscript"
    r"|the\s+article|version\s+to\s+be|(?:the\s+)?publication)\b|\b(?:social|parental|peer"
    r"|need\s+for|gain|job|public)\s+approval\b|\bapproval\s+(?:ratings?|motiv\w*|voting)\b"
    r"|\bwork\s+ethic\b|\bcreative\s?commons\b|\bcreativecom|\bcc[- ]by|\b(?:MIT|GPL|apache"
    r"|BSD)\W+licen|\bopen\s+access\s+licen|\bdata\s+curation\s*\("
    r"|\bapproval\b[^.]{0,60}\bto\s+(?:publish|disseminate)|^\W*(?:ethic\w*\s+(?:approval"
    r"|statement|declaration)s?|ethics)(?:\s+and\s+(?:informed\s+)?consent(?:\s+to\s+"
    r"participate)?)?\W*$|\[\s*(?:add|insert)\b[^\]]*(?:ethic|approv|irb|committee|board)"
    r"|\b(?:how|more|less|very|perceived\s+as|rated\s+as)\s+(?:(?:im)?moral\s+(?:and"
    r"|or)\s+)?(?:un)?ethical\b(?!\s+(?:approv|review|guideline|standard|committee|board"
    r"|principle|rule))|\b(?:moral|fair|honest|trustworthy|responsible"
    r"|acceptable),\s+(?:and\s+|or\s+)?(?:un)?ethical\b,?|\b(?:remind\w*|read|sign(?:ed|ing)"
    r"|shown|violat\w+)\b[^.]{0,40}\bcode\s+of\s+(?:conduct|ethics|honou?r)\b|\b(?:staff"
    r"|employees|members|everyone|participants)\b[^.]{0,40}\b(?:are"
    r"|were)\s+expected\s+to\b[^.]{0,120}\bethical\s+standards\b"
)
# committees or approval in general, in a text that discusses ethics review ("the proposal must
# also be submitted to ethics committees")
_GENERAL = (
    r"\b(?:can|may|might|must|should|would|could|sometimes"
    r"|often)\b[^.]{0,100}\b(?:ethic\w*\s+(?:committees|boards)|review\s+boards)\b"
    r"|\b(?:ethic\w*\s+(?:committees|boards)|review\s+boards)\b[^.]{0,60}\b(?:can|may|might"
    r"|must|should|would|could|sometimes|often)\b|\b(?:getting|obtaining"
    r"|seeking)\s+ethic\w*\s+approval\s+(?:\w+\s+)?(?:takes?|is|can|may)\b"
    r"|\bpre-ethic\w*\s+approval\b"
)
_DONE = (
    r"\b(?:was|were|has\s+been|have\s+been|had\s+been)\s+(?:\w+\s+)?(?:approved|reviewed"
    r"|obtained|granted|given|received|cleared|waived|exempt\w*|conducted|performed|carried)\b"
    r"|\bapproved\s+by\b|\d{3,}"
)
# under a heading about ethics ("Ethics approval and consent to participate"), but not one about
# the ethics of publishing or about consent to publish
_HEADER = (
    r"^(?!.*\bpublication\b).*(\bethic|\bIRB\b|institutional\s+review|animal\s+welfare"
    r"|human\s+subjects|declaration\s+of\s+helsinki)"
)
_UNDER_HEADER = {
    "not_needed": (
        r"^\W*(?:not\s+applicable|n\s?/\s?a|not\s+required|not\s+needed)\b|\b(?:not|no"
        r"|n't)\b[^.]{0,60}\b(?:required|needed|necessary|applicable|relevant)\b|\bwaived\b"
        r"|\bexempt"
    ),
    "approval": r"\bapprov(?:ed|al)\b[^.]{0,120}\b(?:by|from|of|number|no)\b|\bwas\s+(?:reviewed|cleared)\b",
    "permit": (
        r"\b(?:permissions?|permits?|licen[cs]es?|authori[sz]ation"
        r"|authori[sz]ed)\b[^.]{0,120}\b(?:obtained|granted|received|given|issued|by|from"
        r"|under)\b"
    ),
}
# nearly all sentences hold none of these words: a quick first look
_QUICK = (
    r"ethic|ethik|thique|tic[oa]\b|ethisch|review|IRB|IEC|REC|REB|ERB|DEC|METC|CPP|CEEA|IvD"
    "|TVK|CEP|NRES|JEPeM|IACUC|AWERB|CUC|committee|board|animal|dierexp|dierenw|tiers|tierv"
    "|exempt|human|protection|approv|authori[sz]|licen[cs]|permi|clearance|sanctioned"
    r"|helsinki|belmont|2010/63|86/609|home\s+office|care\s+and\s+use|code\s+of"
)
# converted papers can hold a whole page of credits and thanks as one sentence: there each sentence
# is judged on its own
_LONG = 600


def _sentences_of(text: str) -> list[str]:
    """The sentences of a long text, and a sentence that is still long in overlapping pieces."""
    pieces = []
    for s in strsplit(text, r"(?<=[.;?!])\s+(?=[A-Z])", perl=True):
        if len(s) > _LONG:
            pieces += [s[i : i + _LONG] for i in range(0, len(s), 500)]
        else:
            pieces.append(s)
    return pieces


def ethics_kind(
    text: Sequence[str], header: Sequence[str] | None = None, sentences: Sentences | None = None
) -> list[str | None]:
    """The kind of each sentence, one of :data:`KINDS`, or ``None`` when it is no statement.

    *header* is the heading each sentence stands under, if known: under a heading about ethics,
    short sentences count too. *sentences* is a search index of *text*, when there is one already.
    Port of ``.ethics_kind()``.
    """
    s = sentences if sentences is not None else Sentences(list(text))
    kind = np.full(len(text), None, dtype=object)
    look = s.has(_QUICK)
    long = look & np.array([len(t) > _LONG for t in text], dtype=bool)
    look &= ~long
    look &= ~s.has(NOT_A_STATEMENT, among=look)
    general = s.has(_GENERAL, among=look)
    look &= ~general | s.has(_DONE, among=general)
    for k in ("not_needed", "approval", "permit", "rules"):
        hit = s.has("|".join(_PATTERNS[k]), among=look)
        if k == "approval":
            hit = s.has(_ACT, among=hit)
        if k in _PATTERNS_STUDY:
            study = s.has(_STUDY, among=look & ~hit)
            hit |= s.has(_PATTERNS_STUDY[k], among=study)
        kind[hit] = k
        look &= ~hit
    for i in np.flatnonzero(long).tolist():
        found = set(ethics_kind(_sentences_of(text[i])))
        kind[i] = next((k for k in KINDS if k in found), None)
    if header is not None:
        open_ = np.array([k is None for k in kind], dtype=bool)
        open_ &= Sentences(list(header)).has_each(_HEADER)
        open_ &= ~s.has(NOT_A_STATEMENT, among=open_)
        # "parental consent was not required" says nothing about approval
        consent = s.has("consent", among=open_)
        open_ &= ~consent | s.has("ethic|approv|review|IRB|permission", among=consent)
        for k, pattern in _UNDER_HEADER.items():
            hit = s.has(pattern, among=open_)
            kind[hit] = k
            open_ &= ~hit
    return kind.tolist()
