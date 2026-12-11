"""Area of use from a device name (regex, first match wins). Used for deterministic backfill only.

2026-12-11 (Thomas): + "Hearing" (every part of a hearing implant system: cochlear, auditory brainstem, bone
conduction, middle ear, ossicular prostheses, their external sound processors) and + "External / Body Worn"
(non-implanted devices the patient wears or carries on the body in daily life: insulin pumps, CGMs, drug patches,
Holter/event monitors, wearable defibrillators, hearing aids, TENS, smartwatches, braces/orthoses). Body worn only
applies to non-implanted device classes, see body_worn()."""
import re

HEARING_RX = re.compile(
    r"cochlear|auditory brain ?stem|\bABI\b|bone[- ]?conduct|bone[- ]anchored (?:hearing|sound)|\bBAHA\b|\bosia\b|bonebridge|"
    r"\bBCI ?60|\bponto\b|\bsentio\b|\bBI ?300\b|soundbridge|floating mass|middle[- ]ear (?:implant|prosth|transducer)|"
    r"ossic|stapes (?:prosth|piston)|\bcarina\b|\besteem\b|\bmaxum\b|nucleus ?(?:\d|ci|cp|freedom|profile|kanso|implant)|"
    r"\bhi ?res\b|\bclarion\b|advanced bionics|\bmed-?el\b|\bsynchrony\b|\bsonnet\b|\brondo\b|\bkanso\b|\bnaida ci\b|"
    r"neuro zti|hearing (?:implant|system)|implant(?:ed|able)? hearing|sound processor|speech processor|"
    r"hearing aid, bone", re.I)
HEARING_EXCL = re.compile(r"hearing protect|ear ?plug|head ?phone|head ?set|ear defender|noise guard|"
                          r"(?<!bone conduction )(?<!bone-conduction )hearing aid(?!, bone)", re.I)
BODY_WORN_RX = re.compile(
    r"insulin|\bMMT-|paradigm|minimed|\b[5-7]\d0G\b|\banimas\b|omnipod|t: ?slim|\btandem (?:mobi|t)|\bilet\b|"
    r"bionic pancreas|dexcom|freestyle libre|\blibre\b|guardian (?:sensor|link|connect|transmitter)|\benlite\b|"
    r"\bCGM\b|continuous glucose|glucose (?:sensor|monitoring system|transmitter)|eversense (?:transmitter|smart)|"
    r"onetouch ?ping|inset guard|\bsof[- ]?set|quick[- ]?set|patch pump|transdermal|nicotine patch|fentanyl patch|"
    r"drug patch|medicat\w* patch|scopolamine|holter|event (?:monitor|recorder)|\bzio\b|lifevest|"
    r"wearable|hearing aid|smart ?watch|apple watch|fitbit|fitness tracker|activity tracker|smart ring|"
    r"\bTENS\b|transcutaneous (?:electrical )?nerve stim|heat ?wrap|thermacare|warming patch|thermal (?:skin )?patch|"
    r"orthos[ie]s|orthotic|\bbrace\b|cervical collar|neck collar|contact lens|compression (?:stocking|garment|sleeve)|"
    r"ostomy", re.I)
NON_IMPLANTED = ("Active Non-Implanted", "Non-Active Non-Implanted")


MULTI_DEVICE = re.compile(r"pacemaker|defibrillat|\bICD\b|deep brain|\bDBS\b|spinal cord|neurostim|cardiac|"
                          r"neural implants", re.I)


def hearing(name):
    """Part of a hearing implant system; not when the name lists other implant types too (reviews etc.)."""
    return bool(name) and bool(HEARING_RX.search(name)) and not HEARING_EXCL.search(name) \
        and not MULTI_DEVICE.search(name)


def body_worn(name, device_class):
    return bool(name) and device_class in NON_IMPLANTED and bool(BODY_WORN_RX.search(name)) \
        and not re.search(r"hearing protect|noise guard|head ?set|\bhalo\b", name, re.I)


R = [
 ("Other", r"biliary|ureter|duodenal|endometri|intestin|epidural anesth|eye valve|hydrogel spacer|insulin|glucose|ventilat"),
 ("Skeletal", r"lumbosacral|pedicle|spinous|reherniation|bone growth|orthopedic stereotax|shoulder spacer"),
 ("Neurological", r"neurovascular|intrasaccular|intracranial"),
 ("Muscular", r"neuromuscular|muscle|\bEMS\b|tendon|ligament|soft tissue|hernia|abdominal wall|reactiv8|massager"),
 ("Neurological", r"spinal.?cord stim|\bSCS\b|deep brain|\bDBS\b|brain|neuro(?!vascular)|nerve|vagus|\bVNS\b|hypoglossal|subcortical|thalamic|dorsal root|ganglion|occipital|sacral (?:nerve|neuromod)|interstim|stereotaxic|\bEEG\b|electroenceph|cortical|intracranial(?! aneurysm)|cerebr|\bCSF\b|shunt|ventriculo|\bdura (?:mater|substitute|graft|patch|sealant)|dural|cranial|intrathecal|synchromed|prometra|lamitrode|octrode|precision (?:spectra|montage)|proclaim|intellis\b|wavewriter|epilep|parkinson|tremor|transcranial|tumor treatment|optune|stimulator|neurostim|\bIPG\b"),
 ("Cardiovascular", r"pacemaker|pacing|defib|\bICD\b|\bCRT|cardi|heart|(?<!drain )valve(?!.*shunt)|coronary|carotid|aort|vascular|vein|venous|\barter|aneurysm|embol|flow divert|\bstents?\b|ecg|ekg|electrocardio|arrhythm|loop recorder|reveal|linq|ablation|\bVAD\b|ventricular assist|hemodynamic|cardiomems|appendage|watchman|occluder|blood pressure|intravascular|\bport\b|powerport|endotak|ingevity|capsurefix|tendril|\blead\b|oximet|physiological|vital sign|patient monitor|telemetry"),
 ("Skeletal", r"\bhip\b|knee|shoulder|ankle|elbow|\btoe\b|wrist|\bbone(?! conduction)|spinal (?:fix|\bfusion|rod|system)|spin(?:al|e) implant|pedicle|intervertebral|vertebr|\bfusion|screw|\bplates?\b|\brod\b|\bnail\b|\bpins?\b|fixat|orthop|sacroiliac|temporomandibular|skeletal|cervical (?:screw|\bplates?\b|cage)|lumbar|cage|kyphopl|vertebroplasty|joint|fracture|osteo|growing rod|magec|orthosis|external fixator|halo"),
 ("Other", r"biliary|ureter|duodenal|endometri|intestin|epidural anesth|breast|tissue expander|insulin|glucose|cgm|dexcom|libre|urolog|urinary|foley|catheter, urol|bladder|penile|sphincter|gastric|reflux|linx|ophthal|ocular|intraocular|lens|dental|tooth|ear\b|skin|derm|filler|tattoo|wheelchair|oxygen|ventilat|respirat|anesthes|contracep|iud|tubal|essure|mesh, surgical, synthetic, urogyn|biopsy|marker|spaceoar|hydrogel|infusion pump|pump, infusion|endoscop|capsule|suture|wound|bandage|clothing|stretcher|bed\b|gurney|pessary"),
]
RC = [(a, re.compile(p, re.I)) for a, p in R]

def area_from_name(name, device_class=None):
    """Hearing first, then External / Body Worn (non-implanted classes only), then the body-system rules."""
    if not name:
        return None
    if hearing(name):
        return "Hearing"
    if body_worn(name, device_class):
        return "External / Body Worn"
    for a, rx in RC:
        if rx.search(name):
            return a
    return None

