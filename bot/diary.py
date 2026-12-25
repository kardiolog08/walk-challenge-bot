"""Shaxsiy «Қон босими ва қадамлар кундалиги» PDF (doktor 2026-12-23: sovg'a).

make_pdf(ism) -> bytes. A4, 3 bet: yo'riqnoma + 2 bet jadval (31 kun). Matn o'zbek kirillida.
Shrift: assets/fonts/DejaVuSans (kirill harflari ў қ ғ ҳ bor). Klinika nomi yozilmaydi (doktor qoidasi).
"""
from __future__ import annotations

import io
from pathlib import Path

from reportlab.lib import colors
from reportlab.lib.pagesizes import A4
from reportlab.lib.units import mm
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont
from reportlab.pdfgen import canvas

FONTS = Path(__file__).resolve().parent.parent / "assets" / "fonts"
NAVY = colors.HexColor("#1F3A5F")
RED = colors.HexColor("#B3262E")
SOFT = colors.HexColor("#F3F6FA")
LINE = colors.HexColor("#C9D3E0")
GREY = colors.HexColor("#5A6675")

DOCTOR = "Кардиолог Машхура Сирожиддиновна"
PHONES = "+998 88 427 00 88  ·  +998 97 492 00 88  ·  +998 97 427 00 88"

HOW = [
    "Ўлчашдан 30 дақиқа олдин кофе, аччиқ чой ичманг, чекманг, жисмоний иш қилманг.",
    "5 дақиқа тинч ўтиринг: орқангиз суянчиқда, оёқлар чалиштирилмаган, қўл стол устида.",
    "Манжетани яланғоч қўлга, юрак баландлигида тақинг. Ўлчаётганда гапирманг.",
    "Эрталаб (дори ичишдан ва нонуштадан олдин) ва кечқурун ўлчанг.",
    "Ҳар сафар 1 дақиқа оралиқ билан 2 марта ўлчаб, иккинчисини ёзинг.",
    "Ҳар куни бир хил вақтда ўлчанг. Қадамлар сонини кун охирида ёзинг.",
    "Уйда ўлчанган босим тез-тез 135/85 ва ундан юқори бўлса, шифокорингизга айтинг.",
]
URGENT = [
    "Босим 180/110 ва ундан юқори",
    "Кўкракда оғриқ ёки сиқилиш, нафас қисиши",
    "Ҳушдан кетиш, юз ёки қўл-оёқда кучсизлик, нутқ бузилиши",
]
COLS = [("Сана", 22), ("Эрталаб\nбосим", 30), ("Пульс", 17), ("Кечқурун\nбосим", 30), ("Пульс", 17),
        ("Қадамлар", 26), ("Ўзимни ҳис қилишим", 44)]


TIPS = {1: "Масалан: 130/80", 2: "Масалан: 68", 3: "Масалан: 125/80", 4: "Масалан: 64", 5: "Масалан: 8500",
        6: "Масалан: яхши"}


def _field(c, name, x, y, wd, ht, tip="", light=False):
    """Telefonda yoziladigan matn maydoni (chegara va fon yo'q — chop etilganda bo'sh katak ko'rinadi)."""
    c.acroForm.textfield(name=name, tooltip=tip or None, x=x, y=y, width=wd, height=ht,
                         borderWidth=0, borderColor=None, fillColor=None,
                         textColor=colors.white if light else NAVY, fontName="Helvetica", fontSize=11,
                         maxlen=40, forceBorder=False)


def _fonts() -> None:
    if "DV" not in pdfmetrics.getRegisteredFontNames():
        pdfmetrics.registerFont(TTFont("DV", str(FONTS / "DejaVuSans.ttf")))
        pdfmetrics.registerFont(TTFont("DVB", str(FONTS / "DejaVuSans-Bold.ttf")))


def _wrap(text: str, font: str, size: float, width: float) -> list[str]:
    out, cur = [], ""
    for w in text.split():
        t = f"{cur} {w}".strip()
        if pdfmetrics.stringWidth(t, font, size) <= width:
            cur = t
        else:
            out.append(cur)
            cur = w
    return out + ([cur] if cur else [])


def _heart(c, x, y, s, color):
    c.setFillColor(color)
    c.circle(x - s * 0.25, y, s * 0.28, stroke=0, fill=1)
    c.circle(x + s * 0.25, y, s * 0.28, stroke=0, fill=1)
    p = c.beginPath()
    p.moveTo(x - s * 0.52, y - s * 0.07)
    p.lineTo(x, y - s * 0.62)
    p.lineTo(x + s * 0.52, y - s * 0.07)
    p.close()
    c.drawPath(p, stroke=0, fill=1)


def _footer(c, w, page):
    c.setFont("DV", 7.5)
    c.setFillColor(GREY)
    c.drawString(18 * mm, 10 * mm, "Кундалик ташхис ёки даволаш ўрнини босмайди. Натижаларни шифокорингизга кўрсатинг.")
    c.drawRightString(w - 18 * mm, 10 * mm, f"{page}/3")


def _cover(c, ism: str):
    w, h = A4
    c.setFillColor(NAVY)
    c.rect(0, h - 62 * mm, w, 62 * mm, stroke=0, fill=1)
    _heart(c, 30 * mm, h - 30 * mm, 15 * mm, RED)
    c.setFillColor(colors.white)
    c.setFont("DVB", 22)
    c.drawString(44 * mm, h - 27 * mm, "Қон босими ва қадамлар")
    c.drawString(44 * mm, h - 37 * mm, "кундалиги")
    c.setFont("DV", 11)
    c.drawString(44 * mm, h - 48 * mm, DOCTOR + " — челлендж совғаси")

    y = h - 80 * mm
    c.setFillColor(NAVY)
    c.setFont("DVB", 17)
    c.drawString(18 * mm, y, f"{ism} учун")
    c.setFont("DV", 10.5)
    c.setFillColor(GREY)
    for line in _wrap("Ҳар куни бир неча сония ёзиб борсангиз, юрагингиз ҳақида кўп нарсани кўрасиз. "
                      "Қадамлар ва босим ёнма-ён турганда ўзгариш яққол кўринади. Телефонда тўлдириш учун "
                      "файлни PDF иловада очиб, катакчага босинг.", "DV", 10.5, w - 36 * mm):
        y -= 6 * mm
        c.drawString(18 * mm, y, line)

    y -= 12 * mm
    box_h = 80 * mm
    c.setFillColor(SOFT)
    c.roundRect(18 * mm, y - box_h, w - 36 * mm, box_h, 4 * mm, stroke=0, fill=1)
    c.setFillColor(NAVY)
    c.setFont("DVB", 12.5)
    c.drawString(25 * mm, y - 9 * mm, "Босимни тўғри ўлчаш")
    yy = y - 17 * mm
    c.setFont("DV", 10)
    for i, item in enumerate(HOW, 1):
        lines = _wrap(item, "DV", 10, w - 58 * mm)
        c.setFillColor(RED)
        c.setFont("DVB", 10)
        c.drawString(25 * mm, yy, f"{i}.")
        c.setFillColor(colors.black)
        c.setFont("DV", 10)
        for ln in lines:
            c.drawString(32 * mm, yy, ln)
            yy -= 5.2 * mm
        yy -= 1.6 * mm

    y = y - box_h - 8 * mm
    ub = 40 * mm
    c.setStrokeColor(RED)
    c.setLineWidth(1.4)
    c.roundRect(18 * mm, y - ub, w - 36 * mm, ub, 4 * mm, stroke=1, fill=0)
    c.setFillColor(RED)
    c.setFont("DVB", 12.5)
    c.drawString(25 * mm, y - 9 * mm, "Дарҳол 103 га қўнғироқ қилинг, агар:")
    c.setFillColor(colors.black)
    c.setFont("DV", 10.5)
    yy = y - 17 * mm
    for item in URGENT:
        c.drawString(27 * mm, yy, "•  " + item)
        yy -= 6 * mm

    c.setFillColor(NAVY)
    c.setFont("DVB", 10)
    c.drawCentredString(w / 2, 22 * mm, "Қабулга ёзилиш (Тошкент)")
    c.setFont("DV", 10)
    c.drawCentredString(w / 2, 16.5 * mm, PHONES)
    _footer(c, w, 1)


def _table(c, ism: str, first: int, last: int, page: int):
    w, h = A4
    c.setFillColor(NAVY)
    c.rect(0, h - 22 * mm, w, 22 * mm, stroke=0, fill=1)
    _heart(c, 22 * mm, h - 10.5 * mm, 8 * mm, RED)
    c.setFillColor(colors.white)
    c.setFont("DVB", 13)
    c.drawString(30 * mm, h - 13 * mm, "Кундалик")
    c.setFont("DV", 10)
    c.drawRightString(w - 47 * mm, h - 13 * mm, f"{ism}   ·   ой:")
    _field(c, f"oy{page}", w - 45 * mm, h - 16.5 * mm, 27 * mm, 6.5 * mm, light=True)

    x0 = 18 * mm
    total = sum(cw for _, cw in COLS) * mm
    scale = (w - 36 * mm) / total
    widths = [cw * mm * scale for _, cw in COLS]
    top = h - 32 * mm
    head_h = 12 * mm
    c.setFillColor(SOFT)
    c.rect(x0, top - head_h, w - 36 * mm, head_h, stroke=0, fill=1)
    c.setFillColor(NAVY)
    c.setFont("DVB", 8.5)
    x = x0
    for (title, _), cw in zip(COLS, widths):
        parts = title.split("\n")
        for k, part in enumerate(parts):
            c.drawCentredString(x + cw / 2, top - 5 * mm - k * 3.6 * mm + (1.8 * mm if len(parts) == 2 else -1 * mm), part)
        x += cw
    rows = last - first + 1
    row_h = (top - head_h - 20 * mm) / rows
    c.setStrokeColor(LINE)
    c.setLineWidth(0.6)
    y = top - head_h
    c.setFont("DV", 9)
    for i in range(rows):
        if i % 2:
            c.setFillColor(colors.HexColor("#FAFBFD"))
            c.rect(x0, y - row_h, w - 36 * mm, row_h, stroke=0, fill=1)
        c.setFillColor(GREY)
        c.drawString(x0 + 2 * mm, y - row_h / 2 - 1.2 * mm, f"{first + i}.")
        # telefonda to'ldiriladigan maydonlar (doktor 2026-12-23): har katak — yozish maydoni
        x = x0 + widths[0]
        for k, cw in enumerate(widths[1:], 1):
            _field(c, f"k{first + i}_{k}", x + 0.8 * mm, y - row_h + 0.8 * mm, cw - 1.6 * mm, row_h - 1.6 * mm,
                   tip=TIPS.get(k, ""))
            x += cw
        y -= row_h
    # chiziqlar
    c.rect(x0, y, w - 36 * mm, top - y, stroke=1, fill=0)
    yy = top - head_h
    for _ in range(rows):
        c.line(x0, yy, x0 + w - 36 * mm, yy)
        yy -= row_h
    x = x0
    for cw in widths[:-1]:
        x += cw
        c.line(x, top, x, y)
    c.setFillColor(GREY)
    c.setFont("DV", 8)
    c.drawString(x0, y - 5 * mm, "Мақсад: ҳар куни юриш ва босимни назоратда ушлаш. Ўзингизни ёмон ҳис қилсангиз — юришни тўхтатинг.")
    _footer(c, w, page)


def make_pdf(ism: str) -> bytes:
    _fonts()
    buf = io.BytesIO()
    c = canvas.Canvas(buf, pagesize=A4)
    c.setTitle(f"Қон босими ва қадамлар кундалиги — {ism}")
    from reportlab.pdfbase.acroform import PDFFromString
    # telefon ilovalari yozilgan matnni (kirill ham) o'z shrifti bilan ko'rsatsin
    c.acroForm.extras["NeedAppearances"] = PDFFromString("true")
    c.setAuthor(DOCTOR)
    _cover(c, ism)
    c.showPage()
    _table(c, ism, 1, 16, 2)
    c.showPage()
    _table(c, ism, 17, 31, 3)
    c.showPage()
    c.save()
    return buf.getvalue()
