#!/usr/bin/env python3
"""Maakt het jaaroverzicht van Brandweer Holten als PDF en legt de jaartotalen vast in jaren.json.

Gebruik:
    python jaaroverzicht.py                 # kiest zelf het juiste jaar (31 dec: dit jaar, 1 jan: vorig jaar)
    python jaaroverzicht.py --jaar 2026     # een bepaald jaar

De cijfers worden op dezelfde manier berekend als op het dashboard (startwaarden + alarmeringen daarna).
Is het jaar afgelopen (het is na 31 december 23:59 Nederlandse tijd), dan worden de totalen ook in
jaren.json gezet. Het dashboard gebruikt die als 'referentie: vorig jaar'.
"""
import argparse, json, os, sys
from datetime import datetime, timezone
from zoneinfo import ZoneInfo

from update import GROEPEN, GROEP_VAN_TYPE      # dezelfde indeling als het script dat de alarmeringen ophaalt

NL = ZoneInfo("Europe/Amsterdam")
VEH = ["05-5231", "05-5241", "05-5261"]
MAANDEN = ["januari", "februari", "maart", "april", "mei", "juni", "juli", "augustus", "september",
           "oktober", "november", "december"]
LEG = {"Storm/water": "Stormschade", "Gaslucht/stank": "Stank/hind. lucht",
       "Brandmelding (OMS)": "OMS brandmelding", "Overig": "Dienstverlening"}
GCOL = {"Brand": "#d4261c", "Ongeval": "#3b82f6", "Dienstverlening": "#f08a24", "Leefmilieu": "#2f9e8f", "Alarm": "#8a5cf6"}
ROOD = "#d4261c"
DATA, JAREN, MAP = "data.json", "jaren.json", "jaaroverzicht"


def utc(ts):
    return datetime.strptime(ts, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)


def nl(ts):
    return utc(ts).astimezone(NL)


def statistiek(data, jaar):
    """Alle cijfers van één jaar, zoals op het dashboard."""
    off = data.get("startwaarden") or {}
    if str(off.get("jaar")) != str(jaar):
        off = {}
    soorten = data.get("soorten") or {}
    cut = utc(off["tot"]) if off.get("tot") else None
    jr = [i for i in data["incidents"] if nl(i["ts"]).year == jaar]
    nieuw = [i for i in jr if cut is None or utc(i["ts"]) > cut]
    # een melding = alarmeringen met dezelfde tekst binnen 3 uur
    last, meld, soort_m = {}, 0, {}
    for i in sorted(nieuw, key=lambda x: x["ts"]):
        k, t = i.get("tx") or i.get("id"), utc(i["ts"]).timestamp()
        if k not in last or t - last[k] > 3 * 3600:
            meld += 1
            sk = LEG.get(i.get("type"), i.get("type")) or "Dienstverlening"
            soort_m[sk] = soort_m.get(sk, 0) + 1   # soorten tellen per melding
        last[k] = t
    per_maand = [0] * 12
    per_auto_maand = {v: [0] * 12 for v in VEH}
    for i in nieuw:
        m = nl(i["ts"]).month - 1
        per_maand[m] += 1
        for v in VEH:
            if v in i.get("voertuigen", []):
                per_auto_maand[v][m] += 1
    pm = off.get("perMaand") or {}
    for m in range(12):
        per_maand[m] += int((pm.get("totaal") or [0] * 12)[m] or 0)
        for v in VEH:
            per_auto_maand[v][m] += int((pm.get(v) or [0] * 12)[m] or 0)
    auto = {v: sum(1 for i in nieuw if v in i.get("voertuigen", [])) + int(off.get(v) or 0) for v in VEH}
    soort = {}
    for k, n in (off.get("types") or {}).items():
        k = LEG.get(k, k) or "Dienstverlening"
        soort[k] = soort.get(k, 0) + int(n or 0)
    for k, n in soort_m.items():
        soort[k] = soort.get(k, 0) + n
    groepen = {g: {"n": 0, "soorten": []} for g in GROEPEN}
    for k, n in soort.items():
        g = soorten.get(k) or GROEP_VAN_TYPE.get(k) or "Dienstverlening"
        g = g if g in groepen else "Dienstverlening"
        groepen[g]["n"] += n
        groepen[g]["soorten"].append((k, n))
    return {"jaar": jaar, "meldingen": meld + int(off.get("totaal") or 0), "alarmeringen": len(nieuw) + sum(int(n or 0) for n in (off.get("types") or {}).values()),
            "auto": auto, "per_maand": per_maand, "per_auto_maand": per_auto_maand, "groepen": groepen,
            "startwaarden_tot": off.get("tot"), "met_startwaarden": bool(off)}


def lees(pad, standaard):
    if os.path.exists(pad):
        raw = open(pad, encoding="utf-8-sig").read()
        if raw.strip():
            return json.loads(raw)
    return standaard


def maak_pdf(st, pad, stand, definitief, vorig):
    from reportlab.lib import colors
    from reportlab.lib.pagesizes import A4
    from reportlab.lib.styles import ParagraphStyle
    from reportlab.lib.units import mm
    from reportlab.graphics.charts.barcharts import VerticalBarChart
    from reportlab.graphics.shapes import Drawing
    from reportlab.platypus import Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle, KeepTogether

    rood = colors.HexColor(ROOD)
    grijs = colors.HexColor("#74706b")
    lijn = colors.HexColor("#e7e3de")
    jaar = st["jaar"]
    H1 = ParagraphStyle("h1", fontName="Helvetica-Bold", fontSize=22, leading=26, textColor=colors.white)
    SUB = ParagraphStyle("sub", fontName="Helvetica", fontSize=10.5, leading=14, textColor=colors.white)
    H2 = ParagraphStyle("h2", fontName="Helvetica-Bold", fontSize=12.5, leading=16, spaceBefore=14, spaceAfter=6)
    TXT = ParagraphStyle("t", fontName="Helvetica", fontSize=9.5, leading=13)
    KLEIN = ParagraphStyle("k", fontName="Helvetica", fontSize=8, leading=11, textColor=grijs)
    KPI = ParagraphStyle("kpi", fontName="Helvetica-Bold", fontSize=26, leading=28, alignment=1)
    KPIL = ParagraphStyle("kpil", fontName="Helvetica", fontSize=8.5, leading=11, alignment=1, textColor=grijs)

    def pagina(c, d):
        c.saveState()
        c.setFont("Helvetica", 7.5)
        c.setFillColor(grijs)
        c.drawString(18 * mm, 10 * mm, "Brandweer Holten · Jaaroverzicht %d · %s" % (jaar, stand))
        c.drawRightString(A4[0] - 18 * mm, 10 * mm, "Pagina %d" % d.page)
        c.restoreState()

    doc = SimpleDocTemplate(pad, pagesize=A4, leftMargin=18 * mm, rightMargin=18 * mm, topMargin=16 * mm,
                            bottomMargin=18 * mm, title="Brandweer Holten - Jaaroverzicht %d" % jaar,
                            author="Brandweer Holten")
    W = A4[0] - 36 * mm
    el = []

    kop = Table([[Paragraph("Brandweer Holten", SUB)], [Paragraph("Jaaroverzicht %d" % jaar, H1)],
                 [Paragraph(stand, SUB)]], colWidths=[W])
    kop.setStyle(TableStyle([("BACKGROUND", (0, 0), (-1, -1), rood), ("LEFTPADDING", (0, 0), (-1, -1), 14),
                             ("TOPPADDING", (0, 0), (-1, 0), 12), ("BOTTOMPADDING", (0, -1), (-1, -1), 12),
                             ("TOPPADDING", (0, 1), (-1, -1), 1), ("BOTTOMPADDING", (0, 0), (-1, -2), 1)]))
    el += [kop, Spacer(1, 12)]

    cellen = [(str(st["meldingen"]), "meldingen"), (str(st["alarmeringen"]), "alarmeringen")] + \
             [(str(st["auto"][v]), "auto " + v) for v in VEH]
    tabel = Table([[Paragraph(n, KPI) for n, _ in cellen], [Paragraph(t, KPIL) for _, t in cellen]],
                  colWidths=[W / len(cellen)] * len(cellen))
    tabel.setStyle(TableStyle([("BOX", (0, 0), (-1, -1), 0.6, lijn), ("INNERGRID", (0, 0), (-1, -1), 0.6, lijn),
                               ("BACKGROUND", (0, 0), (-1, -1), colors.HexColor("#faf8f6")),
                               ("TEXTCOLOR", (0, 0), (0, 0), rood), ("TOPPADDING", (0, 0), (-1, 0), 10),
                               ("BOTTOMPADDING", (0, 1), (-1, 1), 9)]))
    el.append(tabel)
    uitleg = ("<b>Meldingen</b> zijn unieke meldingen. <b>Alarmeringen</b> tellen ook mee als een voertuig na de eerste "
              "alarmering apart alarm kreeg voor dezelfde melding. Het aantal per soort telt unieke meldingen en komt "
              "samen uit op het totaal. Het aantal per auto telt alarmeringen: elke keer dat dat voertuig is uitgerukt.")
    el += [Spacer(1, 6), Paragraph(uitleg, KLEIN)]
    if vorig:
        el.append(Paragraph("Ter vergelijking, %d: %s meldingen en %s alarmeringen." % (
            jaar - 1, vorig.get("meldingen", "-"), vorig.get("alarmeringen", "-")), KLEIN))

    # per voertuig
    el.append(Paragraph("Per voertuig", H2))
    rijen = [["Voertuig", "Aantal", "Aandeel van alle meldingen"]]
    for v in VEH:
        pct = round(st["auto"][v] / st["meldingen"] * 100) if st["meldingen"] else 0
        rijen.append(["Auto " + v, str(st["auto"][v]), "%d%%" % pct])
    t = Table(rijen, colWidths=[W * .4, W * .2, W * .4])
    t.setStyle(TableStyle([("FONTNAME", (0, 0), (-1, 0), "Helvetica-Bold"), ("FONTSIZE", (0, 0), (-1, -1), 9.5),
                           ("TEXTCOLOR", (0, 0), (-1, 0), grijs), ("LINEBELOW", (0, 0), (-1, -1), 0.5, lijn),
                           ("ALIGN", (1, 0), (1, -1), "RIGHT"), ("ALIGN", (2, 0), (2, -1), "RIGHT"),
                           ("TOPPADDING", (0, 0), (-1, -1), 4), ("BOTTOMPADDING", (0, 0), (-1, -1), 4)]))
    el.append(t)

    # soort uitruk
    el.append(Paragraph("Soort uitruk", H2))
    rijen, stijl = [["Categorie en soort", "Aantal"]], []
    for g in sorted(GROEPEN, key=lambda x: -st["groepen"][x]["n"]):
        gd = st["groepen"][g]
        if gd["n"] <= 0:
            continue
        stijl += [("FONTNAME", (0, len(rijen)), (-1, len(rijen)), "Helvetica-Bold"),
                  ("BACKGROUND", (0, len(rijen)), (-1, len(rijen)), colors.HexColor("#faf8f6")),
                  ("TEXTCOLOR", (0, len(rijen)), (0, len(rijen)), colors.HexColor(GCOL[g]))]
        rijen.append([g, str(gd["n"])])
        for k, n in sorted(gd["soorten"], key=lambda x: (x[0] == g, -x[1])):
            rijen.append(["      " + ("Niet nader gespecificeerd" if k == g else k), str(n)])
    t = Table(rijen, colWidths=[W * .8, W * .2], repeatRows=1)
    t.setStyle(TableStyle([("FONTNAME", (0, 0), (-1, 0), "Helvetica-Bold"), ("FONTSIZE", (0, 0), (-1, -1), 9.5),
                           ("TEXTCOLOR", (0, 0), (-1, 0), grijs), ("LINEBELOW", (0, 0), (-1, -1), 0.4, lijn),
                           ("ALIGN", (1, 0), (1, -1), "RIGHT"), ("TOPPADDING", (0, 0), (-1, -1), 3),
                           ("BOTTOMPADDING", (0, 0), (-1, -1), 3)] + stijl))
    el.append(t)

    # per maand
    d = Drawing(W, 150)
    gr = VerticalBarChart()
    gr.x, gr.y, gr.width, gr.height = 26, 22, W - 36, 118
    gr.data = [st["per_maand"]]
    gr.categoryAxis.categoryNames = [m[:3] for m in MAANDEN]
    gr.categoryAxis.labels.fontName = gr.valueAxis.labels.fontName = gr.barLabels.fontName = "Helvetica"
    gr.categoryAxis.labels.fontSize = 8
    gr.valueAxis.labels.fontSize = 8
    gr.valueAxis.valueMin = 0
    gr.valueAxis.visibleGrid = True
    gr.valueAxis.gridStrokeColor = lijn
    gr.bars[0].fillColor = rood
    gr.bars[0].strokeColor = None
    gr.barLabelFormat = "%d"
    gr.barLabels.fontSize = 7.5
    gr.barLabels.nudge = 6
    gr.groupSpacing = 6
    d.add(gr)
    rijen = [["Maand", "Alarmeringen"] + VEH]
    for m in range(12):
        rijen.append([MAANDEN[m].capitalize(), str(st["per_maand"][m])] + [str(st["per_auto_maand"][v][m]) for v in VEH])
    rijen.append(["Totaal", str(sum(st["per_maand"]))] + [str(sum(st["per_auto_maand"][v])) for v in VEH])
    t = Table(rijen, colWidths=[W * .28] + [W * .18] * 4, repeatRows=1)
    t.setStyle(TableStyle([("FONTNAME", (0, 0), (-1, 0), "Helvetica-Bold"), ("FONTSIZE", (0, 0), (-1, -1), 9.5),
                           ("TEXTCOLOR", (0, 0), (-1, 0), grijs), ("LINEBELOW", (0, 0), (-1, -1), 0.4, lijn),
                           ("ALIGN", (1, 0), (-1, -1), "RIGHT"), ("TOPPADDING", (0, 0), (-1, -1), 3),
                           ("BOTTOMPADDING", (0, 0), (-1, -1), 3), ("FONTNAME", (0, -1), (-1, -1), "Helvetica-Bold"),
                           ("LINEABOVE", (0, -1), (-1, -1), 0.8, grijs)]))
    el.append(KeepTogether([Paragraph("Alarmeringen per maand", H2), d, t]))

    bron = ("Bron: eigen telling tot en met %s" % nl(st["startwaarden_tot"]).strftime("%d-%m-%Y") if st["startwaarden_tot"]
            else "Bron: incidentenoverzicht uit Brandweerrooster") + \
           " aangevuld met alarmeringen van Alarmeringen.nl (CC BY-NC-ND 3.0). Alleen alarmeringen waarbij een 05-52-voertuig is gealarmeerd tellen mee."
    el += [Spacer(1, 10), Paragraph(bron, KLEIN)]
    if not definitief:
        el.append(Paragraph("Dit is een tussenstand: het jaar is nog niet afgelopen.", KLEIN))
    doc.build(el, onFirstPage=pagina, onLaterPages=pagina)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--jaar", type=int)
    ap.add_argument("--nu", help="doen alsof het dit moment is (ISO, voor testen)")
    ap.add_argument("--niet-vastleggen", action="store_true")
    ap.add_argument("--uit", default=MAP)
    a = ap.parse_args()
    nu = datetime.fromisoformat(a.nu.replace("Z", "+00:00")).astimezone(NL) if a.nu else datetime.now(NL)
    jaar = a.jaar
    if not jaar:
        jaar = nu.year if (nu.month == 12 and nu.day == 31) else (nu.year - 1 if (nu.month == 1 and nu.day == 1) else nu.year)
    try:
        data = lees(DATA, {"incidents": []})
        if not isinstance(data.get("incidents"), list):
            raise ValueError('"incidents" ontbreekt')
        jaren = lees(JAREN, {})
    except Exception as e:
        print("::error title=Jaaroverzicht mislukt::%s" % " ".join(str(e).split()))
        return 1
    definitief = nu >= datetime(jaar + 1, 1, 1, 0, 0, tzinfo=NL)
    st = statistiek(data, jaar)
    if definitief:
        stand = "Stand: 31-12-%d 23:59" % jaar
    else:
        stand = "Tussenstand per %s" % nu.strftime("%d-%m-%Y %H:%M")
    vorig = jaren.get(str(jaar - 1)) or None
    if not vorig:
        p = statistiek(data, jaar - 1)
        vorig = {"meldingen": p["meldingen"], "alarmeringen": p["alarmeringen"]} if p["meldingen"] else None
    os.makedirs(a.uit, exist_ok=True)
    pad = os.path.join(a.uit, "Jaaroverzicht-%d.pdf" % jaar)
    maak_pdf(st, pad, stand, definitief, vorig)
    print("PDF gemaakt:", pad, "|", stand, "|", st["meldingen"], "meldingen,", st["alarmeringen"], "alarmeringen")
    if definitief and not a.niet_vastleggen:
        jaren[str(jaar)] = dict({"meldingen": st["meldingen"], "alarmeringen": st["alarmeringen"], "perMaand": st["per_maand"]}, **st["auto"])
        json.dump(jaren, open(JAREN, "w", encoding="utf-8"), ensure_ascii=False, indent=1)
        print("Jaartotalen vastgelegd in", JAREN)
    return 0


if __name__ == "__main__":
    sys.exit(main())
