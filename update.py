#!/usr/bin/env python3
"""Haalt de Alarmeringen.nl-feed voor Holten op en bewaart alarmeringen met een 05-52..-voertuig in data.json.

- Meldingen zonder 05-52..-voertuig (ander korps, ambulance, politie) worden overgeslagen.
- Regels van dezelfde alarmering (zelfde tekst, binnen 10 minuten) worden samengevoegd tot 1 alarmering;
  de voertuigen worden bij elkaar opgeteld.
- Bestaande gegevens in data.json blijven bewaard, zodat de historie groeit.
"""
import json, os, re, sys, urllib.request, urllib.error
import xml.etree.ElementTree as ET
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
import hashlib

FEED = "https://alarmeringen.nl/feeds/city/holten.rss"
OUT = "data.json"
VEH = re.compile(r"\b05-?(52\d\d)\b")      # 05-52.. in de vorm 055231 of 05-5231
FMT = "%Y-%m-%dT%H:%M:%SZ"
WINDOW = 600                                  # seconden: regels binnen 10 min met dezelfde tekst = 1 alarm


# Soort uitruk, bepaald uit de tekst van de melding. De eerste regel die past wint,
# dus de specifieke soorten staan bovenaan. Wat nergens bij past, valt onder Dienstverlening.
RULES = [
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
    ("Ongeval", r"ongeval|aanrijding|\bhv\b"),
    ("Leefmilieu", r"\bgas\b|olie|milieu|chemisch|gevaarlijke stof"),
    ("Alarm", r"\balarm\b"),
    ("Brand", r"\bbr\b|brand|rookontwikkeling"),
]
TYPES = [naam for naam, _ in RULES] + ["Dienstverlening"]
INDELING = 3          # verhoog dit getal als de indeling verandert: alle alarmeringen worden dan opnieuw ingedeeld
# Namen uit eerdere versies worden omgezet naar de huidige.
LEGACY = {"Binnenbrand": "Brand", "Buitenbrand": "Brand", "Voertuigbrand": "Brand",
          "Storm/water": "Stormschade", "Assistentie": "Dienstverlening", "Gaslucht/stank": "Stank/hind. lucht",
          "Brandmelding (OMS)": "OMS brandmelding", "Overig": "Dienstverlening"}


def classify(text):
    for naam, pat in RULES:
        if re.search(pat, text):
            return naam
    return "Dienstverlening"


def fetch():
    path = os.environ.get("FEED_FILE")
    if path:                                  # voor testen met een lokaal bestand
        return open(path, "rb").read()
    req = urllib.request.Request(FEED, headers={
        "User-Agent": "Mozilla/5.0 (compatible; BrandweerHoltenDashboard/1.0; niet-commercieel)",
        "Accept": "application/rss+xml, application/xml, text/xml, */*"})
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            body = r.read()
            print("Feed opgehaald: HTTP", r.status, "-", len(body), "bytes")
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
                    "tx": text, "type": classify(text), "loc": desc or text, "oms": text, "voertuigen": vs})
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


def main():
    try:
        new = parse(fetch())
    except Exception as e:
        print("Feed ophalen/lezen mislukt:", type(e).__name__, "-", e, file=sys.stderr)
        return 1
    data = {"updated": None, "incidents": []}
    if os.path.exists(OUT):
        raw = open(OUT, encoding="utf-8-sig").read()
        if raw.strip():                       # een helemaal leeg bestand mag opnieuw beginnen
            try:
                d = json.loads(raw)
                if not (isinstance(d, dict) and isinstance(d.get("incidents"), list)):
                    raise ValueError('"incidents" ontbreekt of is geen lijst')
            except Exception as e:
                print("FOUT: data.json is niet in orde (%s). Ik pas niets aan, zodat er niets verloren gaat. "
                      "Herstel het bestand (zie de bewerkgeschiedenis op GitHub) en draai opnieuw." % e, file=sys.stderr)
                return 1
            data = d
    changed = merge(data["incidents"], new)
    if data.get("indeling") != INDELING:      # eenmalig: alles opnieuw indelen na een nieuwe indeling
        for e in data["incidents"]:
            e["type"] = classify(e.get("tx", ""))
        data["indeling"] = INDELING
        changed = True
    else:
        for e in data["incidents"]:           # aanvullen of omzetten; een geldige soort die je zelf koos blijft staan
            t = e.get("type")
            if t not in TYPES:
                e["type"] = LEGACY.get(t) or classify(e.get("tx", ""))
                changed = True
    if changed:
        data["incidents"].sort(key=lambda i: i["ts"], reverse=True)
        data["updated"] = datetime.now(timezone.utc).strftime(FMT)
        json.dump(data, open(OUT, "w", encoding="utf-8"), ensure_ascii=False, indent=1)
    print(("bijgewerkt" if changed else "geen wijzigingen"), "-", len(data["incidents"]), "alarmeringen in data.json")
    return 0


if __name__ == "__main__":
    sys.exit(main())
