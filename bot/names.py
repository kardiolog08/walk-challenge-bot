"""Ishtirokchiga murojaat: ism + «aka» / «opa» — «Баходир ака», «Dilnoza opa».

Kontakt nomi turlicha yoziladi: «Пулатов Баходир», «Jamol Temirov», «Хасан ака», «Гулнора».
Familiya va otasining ismi tashlab yuboriladi, ism yoniga aka yoki opa qo'shiladi (ism qaysi
yozuvda bo'lsa, o'sha yozuvda: «ака/опа» yoki «aka/opa»).
Jinsi qaysi tartibda aniqlanadi: nomdagi aka/opa so'zi -> familiya (-ov / -ova) -> ism oxiri.
Aniq bo'lmasa sure=False: bot buni doktorga «❓» bilan ko'rsatadi, /ism buyrug'i bilan to'g'rilanadi.
"""
from __future__ import annotations

import re

FALLBACK = "hurmatli ishtirokchi"

_CYRILLIC = re.compile(r"[Ѐ-ӿ]")
_APOS = str.maketrans({"’": "'", "‘": "'", "ʻ": "'", "ʼ": "'", "`": "'", "´": "'"})

# Nomning o'zida yozilgan murojaat
_HONORIFIC = {
    "aka": "m", "akajon": "m", "ака": "m", "акажон": "m",
    "opa": "f", "opajon": "f", "опа": "f", "опажон": "f", "apa": "f", "апа": "f", "aya": "f", "ая": "f",
}
# Alohida so'z bo'lib keladigan otasining ismi belgisi: «Karim qizi», «Анвар ўғли»
_PATRONYMIC_WORD = {
    "qizi": "f", "кизи": "f", "қизи": "f", "kizi": "f",
    "o'g'li": "m", "ogli": "m", "ugli": "m", "ўғли": "m", "угли": "m", "огли": "m", "оглы": "m",
}
# Familiya / otasining ismi qo'shimchalari (so'z kamida 5 harf bo'lsa)
_FEMALE_SURNAME = ("ova", "eva", "yeva", "ова", "ева", "ёва", "skaya", "ская", "ovna", "evna", "овна", "евна")
_MALE_SURNAME = ("ov", "ev", "yev", "ов", "ев", "ёв", "skiy", "ский", "ovich", "evich", "ович", "евич")
_NEUTRAL_SURNAME = ("zoda", "zade", "зода", "заде")

# Ism oxiriga qarab (familiya ham, aka/opa ham yozilmagan bo'lsa)
_MALE_END = (
    "bek", "бек", "jon", "жон", "boy", "бой", "ulla", "улла", "ullo", "улло", "illo", "илло",
    "iddin", "иддин", "uddin", "уддин", "murod", "мурод", "shod", "шод", "mirzo", "мирзо", "mirza", "мирза",
    "xo'ja", "xoja", "хўжа", "хужа", "хожа", "qul", "kul", "кул", "қул", "nazar", "назар", "aziz", "азиз",
    "iyor", "иёр", "иер", "mad", "мад", "zod", "зод", "dir", "дир", "tosh", "тош", "ota", "ота",
)
_FEMALE_END = (
    "gul", "гул", "niso", "нисо", "nisa", "ниса", "bonu", "бону", "bibi", "биби", "begim", "бегим",
    "moh", "мох", "моҳ", "posha", "поша", "oy", "ой",
)
_MALE_A = {"musa", "муса", "iso", "исо", "mustafa", "мустафа", "hamza", "хамза", "ҳамза", "yahyo", "яхё",
           "murtazo", "муртазо", "rizo", "ризо", "ilya", "илья", "nikita", "никита"}
# Rus tilidagi qisqa ismlar: ko'pincha erkak, lekin aniq emas
_AMBIGUOUS = {"саша", "sasha", "женя", "zhenya", "слава", "slava", "валя", "valya"}


def _norm(word: str) -> str:
    return word.translate(_APOS).lower().strip(".,;:!?-–—_/\\|\"«»*()")


def _surname_gender(w: str) -> str | None:
    if len(w) < 5:
        return None
    if w.endswith(_FEMALE_SURNAME):
        return "f"
    if w.endswith(_MALE_SURNAME):
        return "m"
    if w.endswith(_NEUTRAL_SURNAME):
        return "?"  # «Rahimzoda» familiya, lekin «Shahzoda» — ism: boshqa ism topilmasa ism deb olinadi
    return None


def name_gender(word: str) -> tuple[str, bool]:
    """Ism oxiriga qarab jins: ("m" | "f", aniqmi)."""
    w = _norm(word)
    if w in _AMBIGUOUS:
        return "m", False
    if w in _MALE_A or w.endswith(_MALE_END):
        return "m", True
    if w.endswith(_FEMALE_END):
        return "f", True
    if w.endswith(("a", "а", "я")):
        return "f", True
    return "m", False  # odatda undosh bilan tugagan ism erkaklarniki, lekin istisno ko'p — so'raladi


def _proper(word: str) -> str:
    """«HIMOYAT» -> «Himoyat», «dilnoza» -> «Dilnoza» (aralash yozilgani o'zgarmaydi)."""
    if word.isupper() or word.islower():
        return word[:1].upper() + word[1:].lower()
    return word


def honorific(gender: str, cyrillic: bool) -> str:
    if gender == "f":
        return "опа" if cyrillic else "opa"
    return "ака" if cyrillic else "aka"


def address(clean_name: str) -> tuple[str, bool]:
    """Toza kontakt nomidan murojaat: («Баходир ака», True). Ism topilmasa («hurmatli ishtirokchi», False)."""
    words = [w for w in (clean_name or "").split() if not w.startswith("@") and not any(c.isdigit() for c in w)]
    told = surname = None
    candidates: list[str] = []
    weak: list[str] = []
    for word in words:
        w = _norm(word)
        bare = word.strip(".,;:!?–—_/\\|\"«»*()")
        if not w:
            continue
        if w in _HONORIFIC:
            told = told or _HONORIFIC[w]
            continue
        if w in _PATRONYMIC_WORD:
            surname = surname or _PATRONYMIC_WORD[w]
            if len(candidates) > 1:
                candidates.pop()  # «Dilnoza Karim qizi» — «Karim» otasining ismi
            continue
        g = _surname_gender(w)
        if g == "?":
            weak.append(bare)
            continue
        if g is not None:
            surname = surname or g
            continue
        candidates.append(bare)
    candidates = candidates or weak
    if not candidates:
        return FALLBACK, False
    given = _proper(candidates[0])
    sure_given = len(candidates) == 1
    if told:
        gender, sure = told, True
    elif surname:
        gender, sure = surname, True
    else:
        gender, sure = name_gender(given)
    return f"{given} {honorific(gender, bool(_CYRILLIC.search(given)))}", sure and sure_given
