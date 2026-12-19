#!/usr/bin/env python3
"""Haalt de Alarmeringen.nl-feed voor Holten op en bewaart alarmeringen met een 05-52..-voertuig in data.json.

Elke alarmering krijgt een soort en een groep; nieuwe soorten leert het script zelf (zie "Indeling in soorten").

- Meldingen zonder 05-52..-voertuig (ander korps, ambulance, politie) worden overgeslagen.
- Regels van dezelfde alarmering (zelfde tekst, binnen 10 minuten) worden samengevoegd tot 1 alarmering;
  de voertuigen worden bij elkaar opgeteld.
- Bestaande gegevens in data.json blijven bewaard, zodat de historie groeit.
"""
import json, os, re, sys, urllib.request, urllib.error, urllib.parse
import xml.etree.ElementTree as ET
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
import hashlib

FEED = "https://alarmeringen.nl/feeds/city/holten.rss"
# Uitrukken buiten Holten (Rijssen, Markelo, Bathmen, ...) staan niet in de feed van Holten maar in die van de regio.
# Deze regiofeeds worden er extra bij gehaald. Lukt er een niet, dan gaat het script gewoon door met de rest.
# Er tellen alleen alarmeringen mee waarbij een 05-52-voertuig is gealarmeerd. Feeds kun je zelf toevoegen of weghalen.
EXTRA_FEEDS = [
    "https://alarmeringen.nl/feeds/region/twente.rss",
    "https://alarmeringen.nl/feeds/region/ijsselland.rss",
    "https://alarmeringen.nl/feeds/region/noord-en-oost-gelderland.rss",
]
OUT = "data.json"
VEH = re.compile(r"\b05-?(52\d\d)\b")      # 05-52.. in de vorm 055231 of 05-5231
FMT = "%Y-%m-%dT%H:%M:%SZ"
WINDOW = 600                                  # seconden: regels binnen 10 min met dezelfde tekst = 1 alarm


# ---------------------------------------------------------------------------------------------
# Indeling in soorten en groepen
#
# Elke alarmering krijgt een SOORT (bijv. "Woningbrand") en elke soort hoort bij een GROEP
# (Brand, Ongeval, Dienstverlening, Leefmilieu of Alarm). Het script leert zelf nieuwe soorten:
#   1. Soorten die jij zelf hebt opgegeven (Stormschade, Ass. Ambulance, ...) herkent het aan vaste regels.
#   2. Bij de rest haalt het de soort uit de omschrijving van de melding ("Woningbrand op Dorpsstraat in
#      Holten" wordt "Woningbrand").
#   3. De groep van een nieuwe soort bepaalt het zo: eerst je eigen keuze in indeling.txt, dan wat het al
#      eerder heeft geleerd (staat in data.json onder "soorten"), dan de zoekwoorden, dan de gelijkenis met
#      soorten die het al kent. Lukt dat niet, dan wordt het Dienstverlening.
#   4. Elke keuze wordt onthouden. Pas je in indeling.txt een groep aan, dan geldt dat voortaan voor alle
#      alarmeringen van die soort, ook de oude.
# ---------------------------------------------------------------------------------------------
GROEPEN = ["Brand", "Ongeval", "Dienstverlening", "Leefmilieu", "Alarm"]
RULES = [   # de eerste regel die past wint, dus de specifieke soorten staan bovenaan
    ("Ongeval gev. stof", r"ongeval gev\.? ?stof|gev\.? ?stof ongeval|ongeval.*gevaarlijke stof"),
    ("Autom. gev. stof", r"autom\.? ?gev\.? ?stof|automatisch.*gev\.? ?stof"),
    ("Luid/optisch alarm", r"luid ?/ ?optisch|optisch alarm|luid alarm"),
    ("Rookmelder", r"rookmelder"),
    ("OMS brandmelding", r"\boms\b|brandmelding|brandalarm"),
    ("Brandgerucht", r"brandgerucht"),
    ("Stormschade", r"storm"),
    ("Ass. Ambulance", r"ass\.? ?ambu|tilassistentie|afhijsen|assistentie ambulance"),
    ("Dier in problemen", r"dier in problemen|\bdier\b"),
    ("Stank/hind. lucht", r"stank|hind\.? lucht|gaslucht"),
    ("Liftopsluiting", r"liftopsluiting|opsluiting lift"),
    ("Buitensluiting", r"buitensluiting"),
    ("Ongeval wegvervoer", r"ongeval|aanrijding|\bhv\b"),
    ("Leefmilieu", r"\bgas\b|olie|milieu|chemisch|gevaarlijke stof"),
    ("Alarm", r"\balarm\b"),
    ("Brand", r"\bbr\b|brand|rookontwikkeling"),
]
# De soorten die je zelf hebt opgegeven en de groep waar ze bij horen.
GROEP_VAN_TYPE = {
    "Brand": "Brand", "Brandgerucht": "Brand", "Ongeval": "Ongeval",
    "Ongeval wegvervoer": "Ongeval", "Ongeval spoor": "Ongeval", "Dienstverlening": "Dienstverlening", "Stormschade": "Dienstverlening", "Ass. Ambulance": "Dienstverlening",
    "Dier in problemen": "Dienstverlening", "Liftopsluiting": "Dienstverlening", "Buitensluiting": "Dienstverlening",
    "Leefmilieu": "Leefmilieu", "Stank/hind. lucht": "Leefmilieu", "Ongeval gev. stof": "Leefmilieu",
    "Alarm": "Alarm", "OMS brandmelding": "Alarm", "Rookmelder": "Alarm", "Luid/optisch alarm": "Alarm",
    "Autom. gev. stof": "Alarm"}
INDELING = 4          # verhoog dit getal als de indeling verandert: alle alarmeringen worden dan opnieuw ingedeeld
INDELING_BESTAND = "indeling.txt"
MIN_GELIJKENIS = 0.34
LABEL_MAX = 40


def classify_x(text):
    """Geeft de soort volgens de vaste regels, of None als geen enkele regel past."""
    for naam, pat in RULES:
        if re.search(pat, text):
            return naam
    return None


def classify(text):
    return classify_x(text) or "Dienstverlening"


def detail_label(desc, tx=""):
    """Haalt de soort uit de omschrijving: 'Woningbrand op Reebokkenweg in Holten' -> 'Woningbrand'."""
    d = (desc or "").strip()
    d = re.sub(r"\s+(in|te)\s+holten\s*$", "", d, flags=re.I)
    if re.search(r"\sop\s", d):
        d = d.rsplit(" op ", 1)[0] if " op " in d else re.split(r"\sop\s", d)[0]
    d = d.strip(" .,;:-")
    if not (3 <= len(d) <= LABEL_MAX):
        return None
    if re.match(r"(brandweer|politie|ambulance|ambu)\b", d, re.I):
        return None                           # algemene tekst zonder soort
    if re.search(r"\bbon-\d|\d{4,}", d.lower()) or d.lower() == (tx or "").lower():
        return None
    return d[0].upper() + d[1:]


def _trigrammen(s):
    s = " " + re.sub(r"[^a-z0-9]+", " ", s.lower()).strip() + " "
    return {s[i:i + 3] for i in range(len(s) - 2)}


def gelijkenis(a, b):
    x, y = _trigrammen(a), _trigrammen(b)
    return len(x & y) / len(x | y) if x and y else 0.0


def groep_van(label, regel_soort, soorten, overrides):
    """Bepaalt de groep van een soort. Geeft (groep, hoe) terug."""
    if label in overrides:
        return overrides[label], "jouw keuze"
    if label in soorten:
        return soorten[label], "eerder geleerd"
    if label in GROEP_VAN_TYPE:
        return GROEP_VAN_TYPE[label], "vast"
    if regel_soort:                           # de vaste regels herkenden de melding
        return GROEP_VAN_TYPE[regel_soort], "zoekwoord"
    k = classify_x(label.lower())
    if k:
        return GROEP_VAN_TYPE[k], "zoekwoord"
    bekend = dict(GROEP_VAN_TYPE)
    bekend.update(soorten)
    beste, score = None, 0.0
    for naam, groep in bekend.items():
        if naam == label or naam in GROEPEN:
            continue
        sc = gelijkenis(label, naam)
        if sc > score:
            beste, score = naam, sc
    if beste and score >= MIN_GELIJKENIS:
        return bekend[beste], "gelijkenis met " + beste
    return "Dienstverlening", "standaard"


def bepaal_type(tx, desc, soorten, overrides, nieuw):
    """Geeft de soort van een alarmering. Leert de groep van nieuwe soorten en zet die in 'soorten'."""
    regel = classify_x(tx)
    if regel and regel not in GROEPEN:
        label = regel                         # een soort die jij zelf hebt opgegeven
    else:
        label = detail_label(desc, tx) or regel or "Dienstverlening"
    if label not in GROEP_VAN_TYPE or label in overrides:
        groep, hoe = groep_van(label, regel, soorten, overrides)
        if soorten.get(label) != groep:
            if label not in soorten:
                nieuw.append((label, groep, hoe))
            soorten[label] = groep
    return label


def lees_indeling():
    """Leest indeling.txt: regels als 'Woningbrand = Brand'. Zo corrigeer je een indeling."""
    out = {}
    if not os.path.exists(INDELING_BESTAND):
        return out
    for n, regel in enumerate(open(INDELING_BESTAND, encoding="utf-8-sig"), 1):
        regel = regel.strip()
        if not regel or regel.startswith("#"):
            continue
        if "=" not in regel:
            print("::warning title=indeling.txt::Regel %d overgeslagen (geen '='): %s" % (n, regel))
            continue
        naam, groep = [x.strip() for x in regel.split("=", 1)]
        gevonden = [g for g in GROEPEN if g.lower() == groep.lower()]
        if not naam or not gevonden:
            print("::warning title=indeling.txt::Regel %d overgeslagen, de groep moet een van %s zijn: %s" % (n, ", ".join(GROEPEN), regel))
            continue
        out[naam[0].upper() + naam[1:]] = gevonden[0]
    return out


def fail(titel, bericht):
    """Meldt de fout zo dat GitHub hem in het rode kader bovenaan de run toont."""
    bericht = " ".join(str(bericht).split())
    print("::error title=%s::%s" % (titel, bericht))
    print("FOUT:", bericht, file=sys.stderr)


def fetch(url=None):
    url = url or FEED
    path = os.environ.get("FEED_FILE")
    if path:                                  # voor testen met een lokaal bestand
        return open(path, "rb").read()
    req = urllib.request.Request(url, headers={
        "User-Agent": "Mozilla/5.0 (compatible; BrandweerHoltenDashboard/1.0; niet-commercieel)",
        "Accept": "application/rss+xml, application/xml, text/xml, */*"})
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            body = r.read()
            print("Feed opgehaald (%s): HTTP %s - %d bytes" % (url.rsplit("/", 1)[-1], r.status, len(body)))
            return body
    except urllib.error.HTTPError as e:
        raise RuntimeError("De server van Alarmeringen.nl antwoordde met HTTP %s %s" % (e.code, e.reason))


def parse(xml):
    out = []
    for it in ET.fromstring(xml).iter("item"):
        title = (it.findtext("title") or "").strip().lower()
        desc = (it.findtext("description") or "").strip()
        pub = it.findtext("pubDate")
        if not title or not pub:
            continue
        vs = []
        for m in VEH.finditer(title):
            v = "05-" + m.group(1)
            if v not in vs:
                vs.append(v)
        if not vs:
            continue                          # geen 05-52-voertuig: telt niet mee
        pr = re.match(r"p\s*([123])\b", title)
        text = re.sub(r"\b\d{6}\b", " ", title)           # alle capcodes weg
        text = re.sub(r"^p\s*[123]\s+", "", text)
        text = re.sub(r"\s+", " ", text).strip(" .")
        ts = parsedate_to_datetime(pub).astimezone(timezone.utc)
        out.append({"ts": ts.strftime(FMT), "prio": int(pr.group(1)) if pr else 2,
                    "tx": text, "loc": desc or text, "oms": text, "voertuigen": vs})
    return out


def merge(inc, new):
    changed = False
    for n in sorted(new, key=lambda x: x["ts"]):
        t = datetime.strptime(n["ts"], FMT)
        hit = None
        for e in inc:
            if e["tx"] == n["tx"] and abs((datetime.strptime(e["ts"], FMT) - t).total_seconds()) <= WINDOW:
                hit = e
                break
        if hit:
            for v in n["voertuigen"]:
                if v not in hit["voertuigen"]:
                    hit["voertuigen"].append(v)
                    changed = True
        else:
            n["id"] = hashlib.sha1((n["ts"] + n["tx"]).encode()).hexdigest()[:12]
            inc.append(n)
            changed = True
    return changed


# ----- Locaties op de kaart -----
GEO_URL = "https://api.pdok.nl/bzk/locatieserver/search/v3_1/free"   # gratis zoekdienst van het Kadaster (PDOK), geen sleutel nodig
GEO_MAX = 25            # per run maximaal zoveel opzoekingen
GEO_POGINGEN = 3        # na zoveel keer niets vinden geven we het voor die alarmering op


def straat_van(loc):
    """'Woningbrand op Reebokkenweg in Holten' -> ('Reebokkenweg', 'Holten'). Alleen de straat, nooit een huisnummer."""
    t = (loc or "").strip()
    if " op " not in t:
        return None
    t = t.rsplit(" op ", 1)[1]
    plaats = "Holten"
    if " in " in t:
        t, plaats = t.rsplit(" in ", 1)
    t, plaats = t.strip(), plaats.strip() or "Holten"
    t = re.sub(r"\b(?:Li|Re|Ri)\b\s*-?|\b\d+,\d+\b|\b(?:PKP|BST)\b|\bq\b", " ", t)   # hectometerpaal en wegrestaurant-afkortingen
    t = " ".join(t.split()).strip(" -")
    if not (2 <= len(t) <= 60) or re.search(r"\b\d{5,}\b|bon-", t, re.I):
        return None
    return t, plaats


def pdok(params):
    q = urllib.parse.urlencode(params, doseq=True)
    req = urllib.request.Request(GEO_URL + "?" + q, headers={"User-Agent": "brandweer-holten-dashboard"})
    with urllib.request.urlopen(req, timeout=10) as r:
        return json.loads(r.read().decode("utf-8")).get("response", {}).get("docs", [])


def punt(doc):
    m = re.match(r"POINT\(([-\d.]+) ([-\d.]+)\)", doc.get("centroide_ll", ""))
    return [round(float(m.group(2)), 4), round(float(m.group(1)), 4)] if m else None   # [breedtegraad, lengtegraad]


def geocodeer(straat, plaats):
    """Geeft [lat, lon] van het midden van de straat, of None als er niets gevonden is. Netwerkfouten geven een uitzondering."""
    mock = os.environ.get("GEO_MOCK")
    if mock:                                   # alleen voor tests
        return json.load(open(mock)).get(straat) or None
    pogingen = [{"q": straat, "rows": 1, "fq": ["type:weg", "woonplaatsnaam:" + plaats]}]
    if re.match(r"^[AN]\d+", straat, re.I):    # snelwegen en provinciale wegen horen niet bij één woonplaats
        pogingen.append({"q": straat, "rows": 1, "fq": ["type:weg"]})
    pogingen.append({"q": straat + " " + plaats, "rows": 1, "fq": ["type:weg"]})
    for p in pogingen:
        docs = pdok(p)
        if docs and punt(docs[0]):
            return punt(docs[0])
    return None


def locaties(incidents):
    """Zoekt bij elke alarmering de plek (midden van de straat) op en bewaart die in 'geo'. Geeft True als er iets veranderde."""
    cache = {}
    for e in incidents:
        sp = straat_van(e.get("loc"))
        if sp and isinstance(e.get("geo"), list):
            cache[sp] = e["geo"]
    gedaan, veranderd = 0, False
    for e in sorted(incidents, key=lambda x: x["ts"], reverse=True):
        if isinstance(e.get("geo"), list) or e.get("geo_try", 0) >= GEO_POGINGEN:
            continue
        sp = straat_van(e.get("loc"))
        if not sp:
            e["geo"], e["geo_try"], veranderd = None, GEO_POGINGEN, True
            continue
        if sp in cache:
            e["geo"], veranderd = cache[sp], True
            continue
        if gedaan >= GEO_MAX:
            break
        gedaan += 1
        try:
            g = geocodeer(*sp)
        except Exception as ex:
            print("Locatie opzoeken lukt nu niet (%s: %s), volgende keer opnieuw" % (type(ex).__name__, ex))
            break
        if g:
            e["geo"] = cache[sp] = g
            print("Locatie gevonden: %s, %s -> %s" % (sp[0], sp[1], g))
        else:
            e["geo"], e["geo_try"] = None, e.get("geo_try", 0) + 1
            print("Locatie niet gevonden: %s, %s" % sp)
        veranderd = True
    return veranderd


KAART_ADRES = "Eg 15, Holten"      # het midden van de kaart (de kazerne); de kaart toont 20 km rondom dit adres


def kaartmidden(data):
    """Zoekt het adres van de kaart eenmalig op en bewaart het in data.json. Geeft True als er iets veranderde."""
    k = data.get("kaart")
    if isinstance(k, dict) and k.get("adres") == KAART_ADRES and isinstance(k.get("geo"), list):
        return False
    try:
        mock = os.environ.get("GEO_MOCK")
        if mock:
            g = json.load(open(mock)).get(KAART_ADRES)
        else:
            docs = pdok({"q": KAART_ADRES.replace(",", ""), "rows": 1, "fq": ["type:adres"]})
            g = punt(docs[0]) if docs else None
    except Exception as ex:
        print("Kaartmidden opzoeken lukt nu niet (%s: %s), volgende keer opnieuw" % (type(ex).__name__, ex))
        return False
    if not g:
        print("Adres voor de kaart niet gevonden: " + KAART_ADRES)
        return False
    data["kaart"] = {"adres": KAART_ADRES, "geo": g, "straal_km": 20}
    print("Kaartmidden: %s -> %s" % (KAART_ADRES, g))
    return True


def main():
    try:
        new = parse(fetch())
    except Exception as e:
        fail("Feed ophalen mislukt", "%s - %s" % (type(e).__name__, e))
        return 1
    if not os.environ.get("FEED_FILE"):
        for url in EXTRA_FEEDS:              # extra feeds: een mislukte feed is geen reden om te stoppen
            naam = url.rsplit("/", 1)[-1]
            try:
                extra = parse(fetch(url))
                print("  %s: %d alarmeringen met een 05-52-voertuig" % (naam, len(extra)))
                new += extra
            except Exception as e:
                print("Feed %s overgeslagen (%s: %s)" % (naam, type(e).__name__, e))
    data = {"updated": None, "incidents": []}
    if os.path.exists(OUT):
        raw = open(OUT, encoding="utf-8-sig").read()
        if raw.strip():                       # een helemaal leeg bestand mag opnieuw beginnen
            # gekrulde aanhalingstekens (komen vaak mee bij plakken) worden rechte
            raw = raw.replace("\u201c", '"').replace("\u201d", '"').replace("\u2018", "'").replace("\u2019", "'")
            try:
                d = json.loads(raw)
                if not (isinstance(d, dict) and isinstance(d.get("incidents"), list)):
                    raise ValueError('"incidents" ontbreekt of is geen lijst')
            except Exception as e:
                fail("data.json is niet in orde", "%s. Controleer op data.json de plek van de fout: meestal ontbreekt er een komma "
                     "of staat er een komma of accolade te veel. Er is niets aangepast." % e)
                return 1
            data = d
    if data.get("bron_tot"):                  # alles tot dit moment komt uit het incidentenoverzicht (PDF); de feed voegt alleen nieuwere toe
        new = [n for n in new if n["ts"] > data["bron_tot"]]
    changed = merge(data["incidents"], new)
    soorten = data.get("soorten") if isinstance(data.get("soorten"), dict) else {}
    overrides = lees_indeling()
    vroeger = dict(soorten)
    nieuw = []
    herindelen = data.get("indeling") != INDELING
    for e in data["incidents"]:               # soort bepalen: nieuwe alarmeringen, of alles opnieuw na een nieuwe indeling
        if herindelen or not e.get("type"):
            e["type"] = bepaal_type(e.get("tx", ""), e.get("loc", ""), soorten, overrides, nieuw)
        elif e["type"] not in GROEP_VAN_TYPE and e["type"] not in soorten:
            # een soort die jij zelf in data.json hebt gezet: groep leren
            groep, hoe = groep_van(e["type"], classify_x(e.get("tx", "")), soorten, overrides)
            soorten[e["type"]] = groep
            nieuw.append((e["type"], groep, hoe))
    for naam, groep in overrides.items():     # jouw keuzes uit indeling.txt gaan altijd voor
        if soorten.get(naam) != groep:
            soorten[naam] = groep
    if locaties(data["incidents"]):
        changed = True
    if kaartmidden(data):
        changed = True
    if herindelen:
        data["indeling"] = INDELING
    data["soorten"] = {k: soorten[k] for k in sorted(soorten)}
    if soorten != vroeger or herindelen:
        changed = True
    for label, groep, hoe in nieuw:
        print("Nieuwe soort geleerd: %s -> %s (%s)" % (label, groep, hoe))
    if changed:
        data["incidents"].sort(key=lambda i: i["ts"], reverse=True)
        data["updated"] = datetime.now(timezone.utc).strftime(FMT)
        json.dump(data, open(OUT, "w", encoding="utf-8"), ensure_ascii=False, indent=1)
    print(("bijgewerkt" if changed else "geen wijzigingen"), "-", len(data["incidents"]), "alarmeringen in data.json")
    return 0


if __name__ == "__main__":
    sys.exit(main())
