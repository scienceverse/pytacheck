"""The words that say where a paper's data came from (the patterns of ``R/data-source.R``).

They are metacheck's, unchanged: PCRE, searched without regard to case unless a comment says
otherwise. :mod:`metacheck.modules._data_source` counts them and decides.
"""

from __future__ import annotations

from metacheck.modules._patterns import fill

# months and seasons followed by a year are dates, not citations
MONTHS = (
    "January|February|March|April|May|June|July|August|September|October|November|December"
    "|Spring|Summer|Autumn|Fall|Winter"
)
# the signs that the authors collected data from people or animals; each but `generic` names people
# or animals
KINDS = {
    "consent": (
        r"\b(gave|give|provided|obtained|signed)\s+(their\s+)?(written|verbal|oral|electronic"
        r"|online|digital)?\s*(and\s+\w+\s+)?(informed\s+)?(consent|assent)|consent\s+(was"
        r"|were)\s+obtained|\bconsenting\s+(\w+\s+)?(patients|adults|donors|volunteers"
        r"|participants|parents)|\b(with|after|following)\s+(the\s+"
        r"|their\s+)?(prior\s+)?(written\s+)?informed\s+consent\b|\bverbal\s+consent\b"
    ),
    "recruit": (
        r"\b(were|was|been)\s+recruited\b|\brecruited\s+(via|through|from|using|on)\b"
        r"|\brecruitment\s+(took place|was|occurred)|\bwe\s+(recruited|enrolled)\b"
    ),
    "pay": (
        r"(?-i:\bProlific\b)|\bm-?turk\b|mechanical turk|(?-i:\bS(ona|ONA)\b)|cloudresearch"
        r"|course credits?|\b(were|was)\s+(paid|compensated|reimbursed)\b"
        r"|\bmonetary\s+compensation|gift\s+(cards?|vouchers?)|\bhonorarium\b"
        r"|received\s+[$£€]\s?\d"
    ),
    "sample": (
        r"\bM\s?age\b|\bmean\s+age\b|\bage\s+range\b|\baged\s+(between\s+)?\d"
        r"|\b\d+(\.\d+)?\s?%\s+(were\s+)?(female|women|male|men)\b|\(\s?\d+\s+(female|women"
        r"|males?|men)\b|\b\d+\s+(women|men|females|males)\s+(and|,)"
    ),
    "procedure": (
        r"\b(participants|subjects|patients|volunteers|respondents|children|students"
        r"|adults)\s+(\w+ly\s+)?(completed|performed|viewed|rated|listened|took\s+part"
        r"|participated|were\s+(\w+\s+)?(asked|instructed|presented|shown|randomly"
        "|randomi[sz]ed|told|seated|tested|habituated|familiari[sz]ed|invited|trained"
        r"|informed))|\b(participants|subjects|respondents|volunteers"
        r"|players)\s+(\w+ly\s+)?(decided|chose|earned|received|played|answered|read|saw|heard"
        "|judged|indicated|responded|reported|learned|filled|pressed|gave|provided"
        r"|were\s+(\w+\s+)?(paired|matched|assigned|exposed|required|given|recorded|measured"
        r"|assessed|scanned|fitted))\b|\bwe\s+(tested|recruited|asked"
        r"|invited)\s+([\w-]+\s+){0,4}(participants|adults|infants|children|speakers|students"
        r"|patients|volunteers)|\bwere\s+randomly\s+(assigned|allocated|divided)"
    ),
    "generic": (
        r"\b(data|responses)\s+(were|was)\s+collected\b|\bwe\s+(collected|tested|measured)\b"
        r"|\bdata\s+collection\s+(took\s+place|was\s+(conducted|carried|completed)|began"
        r"|started|lasted)|\bwere\s+excluded\s+(from|because|due)"
    ),
    "interview": (
        r"semi-?structured\s+interviews?|focus\s+groups?\s+(were|was)|\binterviews\s+(were"
        r"|lasted)|\bwe\s+(surveyed|interviewed)\b"
    ),
    "animal": (
        r"\bwere\s+(\w+\s+){0,2}(housed|bred|reared|caught|trapped|netted|ringed|banded|tagged"
        r"|collared|weighed|an(a)?esthe\w+|sedated|euthani[sz]ed|sacrificed|killed|perfused"
        "|darted|immobili[sz]ed|immuni[sz]ed|hatched|electrofished|trawled|noosed"
        r"|radio-?tagged|radio-?collared)\b|\bwe\s+(\w+\s+){0,2}(housed|captured|caught"
        r"|trapped|ringed|banded|tagged|collared|an(a)?esthe\w+|euthani[sz]ed|sacrificed"
        r"|injected|implanted)\b|\bhoused\s+(in|under|individually|singly)|\beuthanasia\b"
        r"|\bear[- ]?tag\w*|\bmarked\s+with\s+([\w-]+\s+){0,3}(tags?|rings?|bands?"
        r"|transponders?)|\bmist[- ]?nets?\b|\belectro-?fish(ed|ing)\b|\btrawl(ed|ing)\b"
        r"|\bhand-?caught\b|\b(caught|captured)\s+(by\s+hand|with\s+(a\s+)?(\w+\s+)?(nets?"
        r"|traps?|noose))|\bseine\s+net\w*|\blive-?trap\w*|\bplayback\s+(experiments?|trials?"
        r"|sessions?)|\b(transmitters?|collars?|loggers?|geolocators?|(PIT|satellite|radio"
        r"|GPS)[- ]?tags?)\s+(were|was)\s+(\w+\s+){0,2}(implanted|attached|fitted|deployed"
        r"|inserted|glued)|\bblood\s+samples?\s+(were|was)\b|\bC57BL|\b(wild-?type|transgenic"
        r"|knock-?out)\s+(mice|rats|animals)"
    ),
    "survey": (
        r"\b(questionnaires?|surveys?|scales)\s+(\w+\s+){0,3}(was|were|has\s+been"
        r"|have\s+been)\s+(\w+\s+){0,2}(distributed|sent|administered|handed|collected"
        r"|completed|returned|filled|conducted|issued|posted|mailed|carried\s+out|recovered"
        r"|given)|\b(distributed|administered|collected|sent|issued|recovered|obtained"
        r"|received|returned)\s+(\w+\s+){0,3}(questionnaires|surveys)\b"
        r"|\bvalid\s+(questionnaires|responses|samples|surveys)|\b(questionnaire|online"
        r"|web-based|telephone|paper|cross-sectional|field)\s+survey\s+(was|of|among|with)\b"
        r"|\bwe\s+(\w+\s+){0,2}(conducted|administered|ran|carried\s+out|distributed)\s+(a|an"
        r"|the|two|three|our)?\s*(\w+[\s-]+){0,3}(survey|questionnaire)"
        r"|\bresponse\s+rate\s+(was|of)|\bconvenience\s+sampl|\bsnowball\s+sampl"
        r"|\bself-(administered|report)\s+(questionnaire|survey|measures?|scales?)\b"
        r"|\bfilled\s+(in|out)\s+(\w+\s+){0,3}questionnaire"
    ),
    "specimen": (
        r"\b(blood|serum|plasma|urine|saliva|salivary|tissue|biops\w+|tumou?r|stool|f(a)?ecal"
        r"|skin|plaque|sputum|swabs?|semen|hair|milk|cord|bone\s+marrow|teeth|tooth|molars"
        r"|premolars)\s*(samples?|specimens?|tissues?)?\s+(were|was)\s+(\w+\s+){0,2}(collected"
        r"|obtained|taken|drawn|sampled|extracted|harvested|acquired)\b|\b(blood|serum|plasma"
        r"|urine|saliva|tissue|tumou?r|stool|f(a)?ecal|sputum)\s+(samples?"
        r"|specimens?)\s+(were\s+)?collected\s+(between|from|during|in|at)\b|\b(teeth|molars"
        r"|premolars|incisors|canines)\b[^.;]{0,40}\bextracted\s+(for|due|because|from"
        r"|during)\b|\bextracted\s+(human\s+)?(\w+\s+){0,2}(teeth|molars|premolars|incisors"
        r"|canines)\b|\b(isolated|obtained|derived|harvested|extracted"
        r"|collected)\s+from\s+(\w+\s+){0,8}(teeth|molars|premolars|patients|donors)\b"
        r"|\b(samples|specimens|tissues|cells)\s+(were\s+)?(\w+\s+){0,3}from\s+(\w+\s+"
        "){0,4}(patients|donors|volunteers|participants|children|women)"
    ),
}
# the kinds that name people or animals, as the rule counts them
PEOPLE_KINDS = (
    "consent",
    "recruit",
    "pay",
    "sample",
    "procedure",
    "interview",
    "animal",
    "survey",
    "specimen",
)
# said of animals, but also of images, cells and data: only with the animals as the subject ("the
# dogs were kept")
_ANIMAL_VERBS = (
    r"[^.;,(]{0,50}\bwere\s+(\w+\s+){0,2}(kept|maintained|trained|tested|purchased|obtained"
    r"|captured|injected|dissected|bled|implanted|fitted|equipped|observed\s+in\s+captivity)\b"
)
# data that others collected, or remains from long ago
NOT_SPECIMEN = (
    r"\b(data\s?sets?|databases?|corpus|archaeolog\w*|fossils?|museums?|excavat\w*|collagen"
    r"|images?|proteins?|knock-?out\s+mice\s+(are|show|exhibit|display))\b"
)
MUSEUM = r"\b(museums?|herbari(um|a)|(study\s+)?skins|fossils?|archaeolog\w*)\b"
# consent of the authors, or to publish
NOT_CONSENT = (
    r"\b(all\s+)?(the\s+)?(co-?)?authors?\b[^.]{0,60}\bconsent|consent\s+(for|to)\s+(publi"
    r"|the\s+publi)"
)
# words for people, and for animals with a backbone (work with insects and most other invertebrates
# needs no approval). "Recruited", "aged", "surveyed", "randomly assigned" and "housed" are also
# said of proteins, sites, plants, plots and paintings, so a sign counts only in a sentence that has
# one of these, or that stands under a heading about participants ("They were paid")
HUMAN = (
    r"\b(participants?|respondents?|interviewees?|informants?|volunteers?|subjects|observers?"
    "|listeners|raters|patients?|clients|children|child|infants?|toddlers|babies|newborns"
    r"|neonates|kindergart\w+|preschool\w*|pupils|students?|undergraduates?|adolescents?"
    "|teenagers|youths?|adults?|elderly|women|woman|men|man|girls?|boys?|females?|males?"
    "|mothers?|fathers?|parents?|caregivers?|couples?|dyads|twins|siblings|spouses|people"
    "|persons?|individuals|humans?|volunteered|workers|m-?turkers|turkers|employees|managers"
    "|teachers|nurses|physicians|dentists|clinicians|doctors|athletes|players|runners"
    "|soldiers|users|consumers|customers|citizens|residents|villagers|farmers|households"
    r"|famil(y|ies)|native\s+speakers|speakers|bilinguals|\d+-year-olds?|M\s?age|controls"
    r"|survivors|migrants|refugees|voters|gamers|musicians|experts)\b"
)
VERTEBRATE = (
    r"\b(mice|mouse|rats?|rodents?|voles?|squirrels?|hamsters?|guinea\s+pigs?|gerbils?"
    "|ferrets?|rabbits?|hares?|monkeys?|macaques?|rhesus|marmosets?|baboons?|lemurs?"
    "|chimpanzees?|bonobos?|gorillas?|orang-?utans?|apes|primates|dogs?|pupp(y|ies)|wolves"
    "|wolf|cats?|horses?|cattle|cows?|calves|sheep|lambs?|goats?|pigs?|piglets?|deer|elk"
    "|bears?|bats?|seals?|dolphins?|whales?|elephants?|birds?|chicks?|chickens?|hens?"
    "|pigeons?|finch(es)?|songbirds?|sparrows?|tits?|warblers?|crows?|ravens?|jays?|parrots?"
    "|owls?|eagles?|penguins?|gulls?|ducks?|geese|nestlings?|fledglings?|fish(es)?|zebrafish"
    "|salmon|trout|sticklebacks?|guppies|sharks?|frogs?|toads?|tadpoles?|salamanders?|xenopus"
    "|amphibians?|lizards?|geckos?|snakes?|turtles?|tortoises?|reptiles?|mammals?"
    "|vertebrates?|fox(es)?|lynx(es)?|otters?|badgers?|beavers?|raccoons?|boars?|moose|bison"
    "|reindeer|caribou|alpacas?|llamas?|camels?|donkeys?|livestock|ungulates?|carnivores?"
    "|hyenas?|meerkats?|lions?|tigers?|leopards?|kangaroos?|wallab(y|ies)|possums?"
    "|marsupials?|shrews?|hedgehogs?|marmots?|chipmunks?|hawks?|falcons?|kestrels?|vultures?"
    "|swans?|quails?|starlings?|magpies?|cockatoos?|corvids?|passerines?|seabirds?"
    "|shorebirds?|waterfowl|raptors?|hatchlings?|alligators?|crocodiles?|iguanas?|skinks?"
    "|newts?|eels?|minnows?|cichlids?|lampreys?|herring|tuna|carp|octopus(es)?|cuttlefish"
    r"|animals?)\b"
)
ANIMAL_SUBJECT = VERTEBRATE + _ANIMAL_VERBS
# the same without the word also used for other animals
SPECIES = VERTEBRATE.replace("|animals?", "")
# "goat anti-mouse antibody" names a reagent
REAGENT = (
    r"\banti-?(mouse|rabbit|rat|goat|human|donkey|chicken|sheep)|\bantibod|\b(polyclonal"
    r"|monoclonal)\b|\b(bovine|horse|goat)\s+serum"
)
# other living things: a paper about these also writes of "animals", "adults", "females" and
# "individuals"
OTHER_LIFE = (
    r"\b(insects?|arthropods?|invertebrates?|drosophila|fruit\s?fl(y|ies)|fl(y|ies)"
    r"|mosquito(es)?|beetles?|weevils?|ants?|(honey|bumble)?\s?bees?|bumblebees?|honeybees?"
    "|wasps?|termites?|butterfl(y|ies)|moths?|caterpillars?|aphids?|crickets?|grasshoppers?"
    "|locusts?|cockroach(es)?|dragonfl(y|ies)|larvae|spiders?|spiderlings|mites?|ticks?"
    "|crabs?|crayfish|lobsters?|shrimps?|daphnia|copepods?|barnacles?|snails?|slugs?|mussels?"
    "|oysters?|clams?|molluscs?|corals?|sponges?|jellyfish|hydra|anemones?|urchins?|starfish"
    r"|sea\s+cucumbers?|nematodes?|c\.\s?elegans|elegans|worms?|earthworms?|planarians?"
    "|plants?|seedlings?|trees?|shrubs?|grasses|leaves|crops?|arabidopsis|fung(i|us)"
    r"|mycorrhiza\w*|yeasts?|cerevisiae|bacteri(a|um|al)|coli|microb\w+|virus(es)?|phages?"
    r"|plankton|phytoplankton|zooplankton|algae?|cell\s+lines?|HeLa|HEK\s?293\w*|organoids?)\b"
)
# people as the unit of a study, which papers about companies, texts, regions or plants hardly name
UNIT = (
    r"\b(participants?|respondents?|interviewees?|informants?|volunteers?|subjects|patients?"
    r"|undergraduates?|infants?|toddlers|preschoolers|\d+-year-olds?|years\s+(old|of\s+age)"
    r"|M\s?age|mean\s+age|observers|listeners|M-?Turk\w*)\b"
)
# people who helped with the work, not the people studied
HELPERS = (
    r"\b(coders?|annotators?|research\s+assistants?|(were|was)\s+(recruited"
    r"|hired)\s+(and\s+trained|to\s+(code|label|annotate|transcribe))|trained\s+(in|on"
    r"|to)\s+(the\s+)?(\w+\s+)?(cod(e|ing)|label+ing|annotat\w+))\b"
)
# parts that say who did the work or who is thanked, not how
HEAD_CREDIT = (
    "acknowledg|contribut|conflict|competing|disclosure|funding|availab|supplement|publisher"
    r"|consent\s+for\s+publication|abbreviations"
)
FUTURE = (
    r"\bwill\s+be\s+(recruited|collected|enrolled|invited|asked|randomi[sz]ed|conducted"
    r"|obtained)|\bwe\s+will\s+(recruit|collect|enrol|invite|conduct|obtain)"
    r"|\bparticipants\s+will\b|\bplanned\s+sample\s+size"
)
FIRST = r"\b(we|our)\b"
# such a sentence can also be about people the authors recruited ("as in Jones et al. (2010),
# subjects were recruited online, although our sample was larger")
OURS = (
    r"\bour\s+(own\s+)?(sample|participants|subjects|respondents|patients)\b"
    r"|\bwe\s+(also\s+)?recruited\b"
)
# a sentence about other people's study (matched with case): an author and year, "et al.", a
# numbered reference, the studies a review included, a meta-analysis, or the original study of a
# secondary analysis
OTHERS = fill(
    r"\b(?!(?:<months>)\b)[A-Z][a-z]+(\s+et\s+al\.?|\s+(and|&)\s+[A-Z][a-z]+)?(,\s*"
    r"|\s*\()(19|20)\d{2}[a-z]?\s*[),;]|\bet\s+al\.?[,\s]|\[\d+(\s*[,–-]\s*\d+)*\]"
    r"|\b(?i:included|eligible|selected|primary|original|individual|reviewed"
    r"|pooled)\s+(\w+\s+){0,2}(?i:studies|trials|articles|papers|reports|publications"
    r"|samples|cohorts)\b|\b(?i:studies|trials|articles|papers|reports|publications"
    r"|cohorts)\s+(\w+\s+){0,6}(?i:enrolled|included|comprising|comprised|involving"
    r"|recruited|reported)\b|(?i:\bmeta-?analy)|(?i:\b(in|of|by|from)\s+the\s+(original"
    r"|parent|primary|main)\s+(study|trial|survey|cohort|authors))",
    months=MONTHS,
)
# figures about groups or things, not about individual people
AGGREGATE = (
    r"\baggregated?\s+(data|statistics|counts|rates|estimates|level|figures)|\b(country"
    "|national|state|county|city|regional|province|provincial|firm|website|tract|area"
    r"|district)-level\s+(\w+\s+){0,2}(data|variables?|statistics|rates?|figures|estimates"
    r"|panel|dataset|indicators?|analys[ie]s|counts|observations)\b|\bno\s+individual-level"
    r"|\bsurveillance\s+data|\bmortality\s+(database|statistics|data)\b"
    r"|global\s+burden\s+of\s+disease|\bgoogle\s+trends\b|\blanguage\s+models?\s+(were"
    r"|was)\s+(tested|evaluated|prompted|queried)"
)
# the paper says itself that it has no data from people
NO_DATA = (
    r"\bno\s+(new\s+|primary\s+|original\s+)?(data|datasets?)\s+(were|was)\s+(collected"
    r"|generated|created|gathered|analy[sz]ed)(?!\s+(in|on|from|at|during|for)\s+(?!(this"
    r"|the\s+(present|current))\b))|\bno\s+(human\s+)?(participants|subjects)\s+(were"
    r"|was)\s+(recruited|involved|tested)|\b(did|does)\s+not\s+involve\s+(any\s+)?(human"
    r"|participants|new\s+data)|\bthis\s+(paper|article"
    r"|manuscript)\s+is\s+(a\s+)?(purely\s+)?(theor|conceptual)"
    r"|\bdata\s+sharing\s+(is\s+)?not\s+applicable"
)
# the authors' own earlier data
EARLIER = (
    r"\bdata\s+(were|was)\s+(collected|drawn|taken)\s+(as\s+part\s+of|from)\s+(a|an|the"
    r"|our)\s+(larger|ongoing|broader|previous|earlier|prior|parent)\b"
    r"|\bpreviously\s+(published|reported|described|collected)\s+(data|dataset|sample|cohort)"
    r"|\bas\s+part\s+of\s+(a|an|the)\s+(larger|ongoing|broader)\s+(study|project|trial)"
    r"|\bbaseline\s+data\s+(from|of)\b|\bsecondary\s+analysis\s+of\s+(our|a"
    r"|the)\s+(\w+\s+){0,3}(trial|study)|\bdata\s+from\s+(our|a)\s+(previous|earlier"
    r"|prior)\s+(study|trial)"
)
# existing data about people: wording that names the source of the data
EXISTING = (
    r"secondary\s+(data\s+)?analys|\bre-?analy[sz]|publicly\s+available\s+(data|dataset)"
    r"|\bopen\s+data\s?set|archival\s+data|existing\s+(data|dataset)|\bdata\s+(were"
    r"|was)\s+(obtained|drawn|taken|retrieved|downloaded|extracted|sourced)\s+from"
    r"|\bwe\s+(used|analy[sz]ed|leveraged)\s+data\s+from|\b(data|participants|patients|records"
    r"|samples)\s+from\s+the\s+[^.;]{0,60}(registry|biobank|cohort|survey|database|study)\b"
    r"|\b(using|from)\s+(electronic\s+)?(health|medical)\s+records"
    r"|\bretrospective(ly)?\s+(cohort|study|analysis|review|chart|observational|identified"
    r"|collected|reviewed)|\bchart\s+review"
)
# a named dataset (matched with case): a proper name ending in Study, Survey, Cohort, Biobank,
# Registry, Initiative or Consortium, or an abbreviation of four or more capitals followed by study,
# cohort, participants or data
_NAMED_STOP = (
    "(?:In|As|For|A|An|The|This|That|Our|Each|Both|Simulation|Pilot|Present|Current"
    "|Qualitative|Quantitative|Longitudinal|Cross-Sectional|Cross-sectional|Observational"
    "|Prospective|Retrospective|Experimental|Main|First|Second|Third|Replication|Validation"
    "|Online|SoSci|Case|Cohort|Feasibility|Original|Previous|Future|Follow-up|Mixed-Methods"
    "|Preregistered|Registered|Empirical|Field|Lab|Laboratory|Supplementary|Study|Experiment"
    "|Survey|Sample|Discovery|Replication|Exploratory|Confirmatory|National|Web|Internet"
    r"|Delphi)\b"
)
NAMED = fill(
    r"\b(?!<stop>)[A-Z][A-Za-z/&-]*(?:\s+(?:of|and|for|the|in|on)"
    r"|\s+(?!<stop>)[A-Z0-9][A-Za-z0-9/&-]*){0,7}\s+(?:Study|Survey|Cohort|Biobank"
    r"|Registry|Initiative|Consortium)\b|\b(?!(?:COVID|ADHD|PTSD|SARS|AIDS|STEM|LGBT\w*"
    r"|ANOVA|GWAS|WEIRD|BOLD|NIRS|RNA\w*|MMSE|OSF"
    r"|APA)\b)[A-Z]{4,}[A-Za-z0-9/-]*\s+(?:study|cohort|release|wave|participants|data"
    r"|dataset)\b",
    stop=_NAMED_STOP,
)
# a heading about the data or the method
HEAD_SOURCE = "method|data|sample|participant|cohort|population|design|setting|subjects"
# an open resource
PUBLIC = (
    r"publicly\s+(available|accessible)|public(ly)?[- ]use\b|open[- ]access\s+(data|dataset"
    r"|database|resource)|(freely|openly)\s+(available|accessible)|available\s+(to"
    r"|for)\s+(all\s+)?(bona\s+fide\s+|qualified\s+|approved\s+|registered\s+)?researchers"
    r"|(downloaded|obtained|accessed|retrieved)\s+from\s+(https?://|the\s+[\w-]+\s+(website"
    r"|repository|portal))|\bno\s+(additional\s+|further\s+|separate\s+)?(ethic\w*|irb"
    r"|institutional)\s+(approval|review)\s+(was|is)\s+(required|needed|necessary)"
    r"|\bexempt(ed)?\s+from\b|\bopen\s+(data|dataset|resource)\b"
)
# not such a resource: data that cannot be shared, or that the authors share
NOT_PUBLIC = (
    r"\b(not|n't|cannot|never|unable|permission)\b[^.]{0,60}\b(public|openly|freely)"
    r"|\bwe\s+(have\s+)?(made|make|share|deposited)\b|\b(data|datasets?"
    r"|materials?)\b[^.;]{0,40}\b(support(s|ing)?|underl(ies|ie"
    r"|ying))\b[^.;]{0,40}\b(findings?|results|conclusions?|stud(y|ies)|article|paper"
    r"|manuscript|work)\b"
)
_PUBLIC_WORD = (
    r"(?:(?!data|cohorts?\b|samples?\b|records?\b|surveys?\b|resources?\b"
    r"|repositor)[\w().\/-]+[\s,]+)"
)
# software that is available, not data: "the publicly available workflow", "the code is freely
# available"
PUBLIC_TOOL = fill(
    r"(<open>[\s,]+<adjective>{0,5}?<tool>|<tool>[\s,]+<word>{0,6}?((is|are|was|were|been|be|made)\s+)+<open>)",
    open=r"(publicly|freely|openly)[\s-]+(available|accessible)",
    # not "available from the website", "available in the package"
    adjective=_PUBLIC_WORD.replace(
        "(?!", r"(?!(from|at|in|via|on|through|for|to|by|under|with)\b|", 1
    ),
    word=_PUBLIC_WORD,
    tool=(
        r"\b(?:(soft|middle)ware|code|scripts?|workflows?|pipelines?|packages?|librar(y|ies)"
        "|toolbox(es)?|toolkits?|tools?|classifiers?|algorithms?|calculators?|apps?"
        r"|applications?|web\s?(server|app)s?|plug-?ins?|containers?|(language|foundation"
        r"|deep\s+learning|machine\s+learning|prediction|predictive|pre-?trained)\s+models?"
        r"|LLMs?|checkpoints?|weights)\b"
    ),
)
# records obtained for this study
RECORDS = (
    r"(cannot|can\s+not|not)\s+be\s+(shared|made\s+(public|available))"
    r"|not\s+publicly\s+available|due\s+to\s+(privacy|legal|ethical|confidentiality"
    r"|data\s+protection)\s+(restrictions|reasons|regulations|concerns)|(hospital"
    r"|medical\s+cent(er|re)|clinic|health\s+system|health\s+service)\S*\s+(records|database"
    r"|data)\b|\b(this|the\s+present|the\s+current)\s+study\s+was\s+approved"
    r"|\bwaiver\s+of\s+(informed\s+)?consent|consent\s+was\s+waived"
)
# records of individual people
INDIVIDUAL = (
    r"(?<!no\s)\b(individual|patient|participant|person)-level\s+(data|records)|\b(patients"
    r"|participants|individuals|adults|children|women|men|respondents)\s+(were"
    r"|was)\s+(included|identified|eligible|excluded|followed|enrolled)"
    r"|\bcohort\s+of\s+[\d,]+\s+\w+|\b(health|medical|hospital|clinical)\s+records\s+of\b"
    r"|\blinked\s+(records|data)"
)
# the paper says it recruited or contacted nobody
NO_RECRUIT = (
    r"\bno\s+(individuals?|patients?|participants?|subjects?|persons?|new\s+\w+)\s+(were"
    r"|was)\s+(recruited|contacted|enrolled|approached)"
)
# a named cohort, biobank or data release as the one that recruited
COHORT = (
    r"\b(cohort|biobank|registry|consortium|panel|release\s+\d|longitudinal\s+study"
    r"|(?-i:[A-Z]{3,})(\s+study)?)\b"
)
# the paper type, named in the title or abstract
TYPE = {
    "review": (
        r"systematic\s+review|scoping\s+review|meta-?analy|umbrella\s+review"
        r"|narrative\s+review|\bprisma\b"
    ),
    "literature": r"literature\s+review|review\s+of\s+the\s+literature",
    "commentary": (
        r"\bin\s+this\s+(commentary|essay|perspective|opinion|viewpoint|piece|comment)\b"
        r"|\bthis\s+(commentary|essay|perspective|editorial|viewpoint)\b"
    ),
    "argue": r"\b(we|I)\s+argue\b",
    "simulation": (
        r"simulation\s+stud|monte\s+carlo|\bwe\s+simulate|\bsimulated\s+(data|datasets)"
        r"|\bsimulations\s+(show|showed|reveal|demonstrate|indicate)|\b(mathematical"
        "|compartmental|agent-based|transmission|microsimulation|deterministic"
        r"|stochastic)\s+(transmission\s+)?model|(?<!equation\s)\bmodell?ing\s+study\b"
    ),
    "tutorial": (
        r"\btutorial\b|\bprimer\b|\bR\s+package\b|\bintroduc\w+\s+(a|an"
        r"|the)\s+(new\s+)?(method|tool|package|approach|framework)"
    ),
    "protocol": r"\bprotocol\b|registered\s+report|stage\s+1",
}
CASE = (
    r"\bcase\s+(report|series)|\b(a|an\s+unusual|a\s+rare)\s+case\s+of\b"
    r"|\bin\s+an?\s+([\w-]+\s+){0,3}patient\s+with\b|\bwe\s+(report|present|describe)\s+(a|the"
    r"|an|two|three)\s+(\w+\s+){0,3}(case|patient)s?\b"
)
REVIEW_TITLE = (
    r"^\W*((a|an|the)\s+)?(\w+\s+){0,2}review\b|\breview\s+of\b|\b(a"
    r"|an)\s+([\w-]+\s+){0,3}(review|overview)\b|\breview\W*$"
)
COMMENT_TITLE = (
    r"\bcommentary\b|^\s*(a\s+)?(comment|reply|rejoinder|editorial)\b|(^"
    r"|[.:?!]\s+)(a\s+)?response\s+to\b|\b(comment\s+on|reply\s+to|rejoinder\s+to)\b"
    r"|\b(perspective\s+on|viewpoint|manifesto|position\s+(paper|statement)"
    r"|consensus\s+statement|a\s+call\s+(for|to)|special\s+issue|book\s+review)\b"
)
# the type of the article, as the publisher declares it (info.article_type)
DECLARED = {
    "comment": (
        r"comment|editorial|discussion|letter|book-?\s?review|opinion|perspective|viewpoint"
        "|introduction|obituary|news|reply|response"
    ),
    "review": "^review|review-article|systematic|meta-?analy|literature",
}
# the same kinds of paper, suggested only by sentences in the body
BODY = {
    "simulation": (
        r"simulation\s+stud|monte\s+carlo|\bwe\s+simulated\b|\bsimulated\s+(data|datasets?"
        r"|samples|participants)|\bdata\s+(were|was)\s+(simulated|generated)"
        r"|number\s+of\s+(simulations|iterations|replications|repetitions)"
        r"|\b\d[\d,]*\s+(simulations|simulated|iterations|replications|repetitions)\b"
        r"|simulation\s+conditions|set\.seed|data[- ]generating"
    ),
    "review": (
        r"databases?\s+(were|was)\s+searched|search\s+strateg|\bwe\s+searched\b|search\s+terms"
        r"|\bprisma\b|inclusion\s+criteria\s+for\s+(studies|articles)"
    ),
    "papers": (
        r"\b(coded|screened)\b.{0,40}\b(articles|papers|publications|preregistrations"
        r"|abstracts)\b|\barticles\s+published\s+in\b|\bsample\s+of\s+(articles|papers"
        r"|publications)\b"
    ),
    "theory": r"\btheorem\b|\blemma\b|\bcorollary\b",
}
HEAD_PARTICIPANTS = (
    r"^\s*([0-9.]+\s*)?(participants?|subjects|sample|procedures?|apparatus|stimuli"
    r"|participants\s+and\s+procedures?|recruitment|study\s+population|animals)\s*$"
)
HEAD_METHOD = (
    r"method|participant|subject|\bpatients?\b|\banimals?\b|\bsamples?\b|procedure|\bdesign\b"
    r"|material|measure|recruit|study\s+population|data\s+collection|setting|(study"
    r"|experiment)\s*\d"
)
# Well-known open resources: names of research resources that any researcher can download or apply
# for, and that come already de-identified. ethics_check does not ask for an ethics statement for a
# paper that analyses one of these. The list was written from general knowledge, not from the papers
# the rule was tested on; add names here.
OPEN_RESOURCES = (
    r"\bUK\s+Biobank\b",
    r"\bNHANES\b",
    r"National\s+Health\s+and\s+Nutrition\s+Examination\s+Survey",
    r"\bBRFSS\b",
    r"Behavioral\s+Risk\s+Factor\s+Surveillance",
    r"\bNHIS\b",
    r"National\s+Health\s+Interview\s+Survey",
    r"\bMEPS\b",
    r"Medical\s+Expenditure\s+Panel\s+Survey",
    r"\bNSDUH\b",
    r"National\s+Survey\s+on\s+Drug\s+Use",
    r"\bYRBSS?\b",
    r"Youth\s+Risk\s+Behavior",
    r"\bAdd\s+Health\b",
    r"National\s+Longitudinal\s+(Study|Survey)\s+of\s+(Adolescent|Youth)",
    r"\bNLSY\d*\b",
    r"Health\s+and\s+Retirement\s+Study",
    r"English\s+Longitudinal\s+Study\s+of\s+Age?ing",
    r"Survey\s+of\s+Health,?\s+Age?ing\s+and\s+Retirement\s+in\s+Europe",
    r"\bCHARLS\b",
    r"\bMIDUS\b",
    r"Midlife\s+in\s+the\s+United\s+States",
    r"\bABCD\s+[Ss]tudy",
    r"Adolescent\s+Brain\s+Cognitive\s+Development",
    r"\bAll\s+of\s+Us\b",
    r"\bADNI\b",
    r"Alzheimer.s\s+Disease\s+Neuroimaging\s+Initiative",
    r"\bPPMI\b",
    r"Parkinson.s\s+Progression\s+Markers",
    r"Human\s+Connectome\s+Project",
    r"\bOpenNeuro\b",
    r"\bMIMIC-?(III|IV|CXR)?\b",
    r"\beICU\b",
    r"\bPhysioNet\b",
    r"\bTCGA\b",
    r"Cancer\s+Genome\s+Atlas",
    r"\bGTEx\b",
    r"1000\s+Genomes",
    r"\bgnomAD\b",
    r"Gene\s+Expression\s+Omnibus",
    r"\bdbGaP\b",
    r"\bSEER\s+(database|program|registry|data)",
    r"Demographic\s+and\s+Health\s+Surveys?",
    r"Multiple\s+Indicator\s+Cluster\s+Surveys?",
    r"World\s+Values\s+Survey",
    r"European\s+Social\s+Survey",
    r"General\s+Social\s+Survey",
    r"Understanding\s+Society",
    r"\bUKHLS\b",
    r"British\s+Household\s+Panel",
    r"Millennium\s+Cohort\s+Study",
    r"British\s+Cohort\s+Study",
    r"National\s+Child\s+Development\s+Study",
    r"British\s+Social\s+Attitudes",
    r"Socio-?Economic\s+Panel",
    r"\bLISS\s+panel",
    r"\bHILDA\b",
    r"\bPISA\b",
    r"\bTIMSS\b",
    r"\bPIRLS\b",
    r"\bICILS\b",
    r"Early\s+Childhood\s+Longitudinal\s+Study",
    r"Fragile\s+Families",
    r"Future\s+of\s+Families",
    r"Global\s+Burden\s+of\s+Disease",
    r"\bFinnGen\b",
    r"\bKaggle\b",
    r"American\s+Community\s+Survey",
    r"Current\s+Population\s+Survey",
    r"\bIPUMS\b",
    "Eurobarometer",
    "Afrobarometer",
    r"American\s+National\s+Election\s+Stud",
    r"Cooperative\s+(Congressional\s+)?Election\s+Study",
    r"Project\s+Implicit",
    r"\bCHILDES\b",
    r"\bTalkBank\b",
    r"National\s+Survey\s+of\s+Children.s\s+Health",
    r"\bNESARC\b",
    r"Monitoring\s+the\s+Future",
    r"China\s+Family\s+Panel\s+Studies",
    r"China\s+Health\s+and\s+Nutrition\s+Survey",
    r"\bKNHANES\b",
    r"Longitudinal\s+Aging\s+Study\s+in\s+India",
    r"\bICPSR\b",
    r"UK\s+Data\s+Service",
    r"Human\s+Mortality\s+Database",
    r"\bGWAS\s+Catalog\b",
    r"\bOpenAlex\b",
    r"Violence\s+Against\s+Children\s+(and\s+Youth\s+)?Surveys?",
    r"\b[Pp]airfam\b",
    r"\bCILS4EU\b",
    r"\bTwinLife\b",
    r"Gallup\s+World\s+Poll",
    r"\bSOEP\b",
    r"\bEVS\b",
    r"European\s+Values\s+Study",
    r"International\s+Social\s+Survey",
    "Latinobar[^ ]metro",
    r"\bFAERS\b",
    r"Adverse\s+Event\s+Reporting\s+System",
    r"Household,?\s+Income\s+and\s+Labour\s+Dynamics",
    r"German\s+Family\s+Panel",
    r"National\s+Educational\s+Panel\s+Study",
)
# signs in the results of other modules
COL_ID = (
    "^(participant|subject|subj|ppt|pp|pid|prolific|worker|response|respondent|user)_?(id|nr"
    "|no|num|number|code)?$|^(id|sub|ppn|responseid|workerid|prolific_pid)$"
)
COL_SIM = (
    r"^(iter|iteration|rep|replication|seed|nsim|n_sim|sim|bias|rmse|mse|coverage|true_\w+"
    r"|power|type_?1|alpha)(_|\d|$)"
)
FILE_MATERIAL = (
    r"\.(qsf|lss|psyexp|psydat|osexp|iqx|jasp|ebs\d?|es\d?)$|jspsych|consent|debrief"
    "|questionnaire|survey|stimul|instruction|ethic|irb|information[ _-]?sheet|recruit"
)
FILE_SIM = r"simulat|\bsim[_-]|_sim\b|monte"
PREREG_PEOPLE = (
    r"participant|recruit|prolific|mturk|respondent|sample\s+of|students|patients|children|adults"
)
HUMAN_CONCEPTS = ("age", "gender", "race", "reaction_time", "likert", "accuracy")
