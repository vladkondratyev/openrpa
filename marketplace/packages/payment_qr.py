"""QR-код для оплаты по ГОСТ Р 56042-2014 («Стандарты финансовых операций. Двумерные символы штрихового кода
для осуществления платежей физических лиц»): счета, квитанции, письма клиентам."""
import re

from rpa_engine import Param, block

PACKAGE = {"name": "payment_qr", "version": "1.0.0", "title": "QR-код для оплаты (ГОСТ Р 56042-2014)",
           "requirements": ["qrcode[pil]"]}

_REQUIRED = ("Name", "PersonalAcc", "BankName", "BIC", "CorrespAcc")


def payment_string(fields: dict) -> str:
    """ST00012|Name=…|PersonalAcc=…|BankName=…|BIC=…|CorrespAcc=…|… (2 — кодировка UTF-8)."""
    data = {k: str(v).strip() for k, v in fields.items() if v not in (None, "")}
    missing = [k for k in _REQUIRED if not data.get(k)]
    if missing:
        raise ValueError("Не заполнены обязательные реквизиты: " + ", ".join(missing))
    if not re.fullmatch(r"\d{9}", data["BIC"]):
        raise ValueError("БИК — 9 цифр")
    for k in ("PersonalAcc", "CorrespAcc"):
        if not re.fullmatch(r"\d{20}", data[k]):
            raise ValueError(f"{k} — 20 цифр")
    if "Sum" in data:  # в копейках, целым числом
        rub = float(str(data["Sum"]).replace(" ", "").replace(",", "."))
        data["Sum"] = str(round(rub * 100))
    parts = [f"{k}={data.pop(k)}" for k in _REQUIRED]
    parts += [f"{k}={v}" for k, v in data.items()]
    return "ST00012|" + "|".join(p.replace("|", "/") for p in parts)


_PARAMS = [Param("name", "Получатель (Name)", required=True), Param("account", "Счёт получателя (PersonalAcc)", required=True),
           Param("bank", "Банк (BankName)", required=True), Param("bic", "БИК", required=True),
           Param("corr", "Корр. счёт (CorrespAcc)", required=True), Param("inn", "ИНН получателя (PayeeINN)"),
           Param("kpp", "КПП"), Param("amount", "Сумма, руб."), Param("purpose", "Назначение платежа"),
           Param("extra", "Доп. поля (выражение-словарь)", "expression",
                 help="Например {'LastName': fam, 'PersAcc': лицевой_счёт}")]


def _fields(ctx, p):
    f = {"Name": p["name"], "PersonalAcc": p["account"], "BankName": p["bank"], "BIC": p["bic"],
         "CorrespAcc": p["corr"], "PayeeINN": p.get("inn"), "KPP": p.get("kpp"), "Sum": p.get("amount"),
         "Purpose": p.get("purpose")}
    if p.get("extra"):
        f.update(ctx.eval(p["extra"]) or {})
    return f


@block("payment_qr.string", "Строка QR для оплаты", "Банк",
       params=_PARAMS + [Param("result", "Записать в", "variable", required=True, default="qr_string")],
       description="Строка по ГОСТ Р 56042-2014 — для печати в счёте или передачи в генератор QR.")
def string(ctx, p):
    ctx.vars[p["result"]] = payment_string(_fields(ctx, p))


@block("payment_qr.image", "QR-код для оплаты (PNG)", "Банк",
       params=_PARAMS + [Param("path", "Сохранить в файл", required=True, default="qr.png"),
                         Param("result", "Строка QR в", "variable", default="qr_string")],
       description="PNG с QR-кодом для оплаты; файл прикладывается к запуску. Нужен пакет qrcode[pil] на роботе.")
def image(ctx, p):
    try:
        import qrcode
    except ImportError:
        raise RuntimeError("На роботе нет библиотеки qrcode: pip install \"qrcode[pil]\"") from None
    text = payment_string(_fields(ctx, p))
    img = qrcode.make(text, error_correction=qrcode.constants.ERROR_CORRECT_M)
    img.save(p["path"])
    if p.get("result"):
        ctx.vars[p["result"]] = text
    with open(p["path"], "rb") as fh:
        ctx.add_artifact("qr.png", fh.read(), "image/png")
