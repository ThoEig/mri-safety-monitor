"""Group the many spellings of a manufacturer under one display name, for the
dashboard's filter and chart. The name as stated in the source is kept too.

Rules match on the company name in the string; acquisitions are not merged,
except St. Jude Medical -> Abbott (Thomas, 2026-12-10; the pipeline does the same)
and renamings of the same company (Toshiba Medical -> Canon Medical, Stimwave -> Curonix).
Add a line to RULES when a new spelling shows up."""
import re

RULES = [
    (r"medtronic|^mdt\b|sofamor danek|warsaw orthop", "Medtronic"),
    (r"st\.? ?jude", "Abbott"),
    (r"abbott", "Abbott"),
    (r"boston scientific", "Boston Scientific"),
    (r"c\.? ?r\.? bard|^bard\b|davol", "C.R. Bard"),
    (r"becton|^bd\b|carefusion", "BD (Becton Dickinson)"),
    (r"philips|phillips|respironics", "Philips"),
    (r"invivo", "Invivo"),
    (r"^ge\b|general electric|ge healthcare|ge medical|ge hangwei|ge yokogawa|datex.?ohmeda", "GE HealthCare"),
    (r"siemens", "Siemens Healthineers"),
    (r"cochlear", "Cochlear"),
    (r"allergan", "Allergan"),
    (r"^mentor", "Mentor"),
    (r"biotronik", "Biotronik"),
    (r"med-?el\b", "MED-EL"),
    (r"advanced bionics", "Advanced Bionics"),
    (r"brainlab", "Brainlab"),
    (r"iradimed", "Iradimed"),
    (r"livanova|cyberonics|sorin", "LivaNova"),
    (r"maquet|getinge", "Getinge (Maquet)"),
    (r"depuy|synthes", "DePuy Synthes"),
    (r"ethicon", "Ethicon"),
    (r"codman|medos", "Codman"),
    (r"integra", "Integra LifeSciences"),
    (r"stryker", "Stryker"),
    (r"zimmer|biomet", "Zimmer Biomet"),
    (r"smith ?& ?nephew", "Smith & Nephew"),
    (r"bayer|medrad", "Bayer"),
    (r"hitachi", "Hitachi"),
    (r"fujifilm", "Fujifilm"),
    (r"toshiba medical|canon medical", "Canon Medical"),
    (r"stimwave|curonix", "Curonix (Stimwave)"),
    (r"nevro", "Nevro"), (r"dexcom", "Dexcom"), (r"insulet", "Insulet"), (r"tandem diabetes", "Tandem Diabetes Care"),
    (r"torax", "Torax Medical"), (r"flowonix", "Flowonix"), (r"monteris", "Monteris Medical"),
    (r"nalu medical", "Nalu Medical"), (r"saluda", "Saluda Medical"), (r"edwards lifesciences", "Edwards Lifesciences"),
    (r"covidien", "Covidien"), (r"microport", "MicroPort"), (r"zoll", "Zoll"), (r"hamilton medical", "Hamilton Medical"),
    (r"imris", "IMRIS"), (r"elekta", "Elekta"), (r"coloplast", "Coloplast"), (r"gore", "W.L. Gore"),
    (r"arthrex", "Arthrex"), (r"conmed", "ConMed"), (r"penumbra", "Penumbra"), (r"neuropace", "NeuroPace"),
    (r"microvention", "MicroVention"), (r"dr[aä]ger", "Dräger"), (r"terumo", "Terumo"), (r"teleflex", "Teleflex"),
    (r"^3m\b", "3M"), (r"smiths medical", "Smiths Medical"), (r"^cook\b", "Cook Medical"), (r"avanos", "Avanos"),
    (r"vyaire", "Vyaire"), (r"rice creek", "Rice Creek Manufacturing"), (r"guidant|cardiac pacemakers|^cpi\b", "Guidant (CPI)"),
    (r"merge healthcare", "Merge Healthcare"), (r"roche", "Roche"), (r"hologic", "Hologic"), (r"fonar", "Fonar"),
    (r"exactech", "Exactech"), (r"nonin", "Nonin"), (r"genzyme", "Genzyme"), (r"merz", "Merz"),
]
UNKNOWN = re.compile(r"^(unk|unknown.*|\*+|-+|n/?a|none|not stated|not applicable|ni)$", re.I)
SUFFIX = re.compile(
    r"[\s,.]+(inc|llc|ltd|limited|corp|corporation|co|company|gmbh|ag|sa|s\.a|sas|sarl|s\.r\.l|srl|bv|b\.v|plc|"
    r"pty|kg|kgaa|ab|a/s|as|oy|spa|s\.p\.a|nv|lp|l\.p|us|usa)\.?$", re.I)
COMPILED = [(re.compile(p, re.I), n) for p, n in RULES]


def canonical_manufacturer(name: str | None) -> str:
    if not name or UNKNOWN.match(name.strip()):
        return "Not stated"
    for rx, out in COMPILED:
        if rx.search(name):
            return out
    s = re.sub(r"\s*[-(].*$", "", name.strip())          # drop "- 1018233", "(COVINGTON)"
    s = re.sub(r"\s+", " ", s).strip(" ,.")
    prev = None
    while prev != s:
        prev, s = s, SUFFIX.sub("", s).strip(" ,.")
    if not s:
        return "Not stated"
    if s.isupper() or s.islower():
        s = " ".join(w if len(w) <= 3 and w.isupper() and not w.isalpha() else w.capitalize() for w in s.split())
    return s
