"""Транслитерация ФИО по правилам ICAO Doc 9303, по которым ФИО пишется латиницей в загранпаспортах РФ,
и сверка латинского написания с кириллическим — для KYC, анкет и проверки документов иностранного образца."""
from rpa_engine import Output, Param, block

PACKAGE = {"name": "translit_icao", "version": "1.0.0", "title": "Транслитерация ФИО (ICAO, загранпаспорт)"}

_MAP = {"а": "a", "б": "b", "в": "v", "г": "g", "д": "d", "е": "e", "ё": "e", "ж": "zh", "з": "z", "и": "i",
        "й": "i", "к": "k", "л": "l", "м": "m", "н": "n", "о": "o", "п": "p", "р": "r", "с": "s", "т": "t",
        "у": "u", "ф": "f", "х": "kh", "ц": "ts", "ч": "ch", "ш": "sh", "щ": "shch", "ъ": "ie", "ы": "y",
        "ь": "", "э": "e", "ю": "iu", "я": "ia"}


def transliterate(text: str, upper: bool = True) -> str:
    out = []
    for ch in str(text or ""):
        low = ch.lower()
        if low in _MAP:
            lat = _MAP[low]
            out.append(lat.upper() if (upper or ch.isupper()) else lat)
            if ch.isupper() and not upper and len(lat) > 1:
                out[-1] = lat[0].upper() + lat[1:]
        else:
            out.append(ch.upper() if upper else ch)
    return "".join(out)


def _norm(text: str) -> str:
    return "".join(c for c in str(text or "").upper() if c.isalpha())


@block("translit_icao.name", "ФИО латиницей (загранпаспорт)", "Документы",
       params=[Param("text", "ФИО кириллицей", required=True),
               Param("upper", "Заглавными буквами", "boolean", default=True),
               Param("result", "Записать в", "variable", required=True, default="latin")],
       description="Иванов Пётр Щукин → IVANOV PETR SHCHUKIN. Правила ICAO: ж=zh, х=kh, ц=ts, щ=shch, ъ=ie, ю=iu, я=ia.")
def name(ctx, p):
    ctx.vars[p["result"]] = transliterate(p["text"], bool(p["upper"]))


@block("translit_icao.compare", "Сверить ФИО: кириллица ↔ латиница", "Документы",
       params=[Param("cyrillic", "ФИО кириллицей", required=True),
               Param("latin", "ФИО латиницей (из документа)", required=True)],
       outputs=[Output("match", "совпало"), Output("mismatch", "расхождение")],
       description="Ветка «совпало» или «расхождение»; в last_translit — ожидаемое написание. "
                   "Учитывает прежние варианты написания (ya/ia, yu/iu, h/kh), чтобы не браковать документы, выданные по старым правилам.")
def compare(ctx, p):
    expected = transliterate(p["cyrillic"])
    ctx.vars["last_translit"] = expected
    got = _norm(p["latin"])
    variants = {_norm(expected)}
    legacy = _norm(expected).replace("IA", "YA").replace("IU", "YU")
    variants |= {legacy, legacy.replace("KH", "H"), _norm(expected).replace("KH", "H")}
    return "match" if got in variants else "mismatch"
