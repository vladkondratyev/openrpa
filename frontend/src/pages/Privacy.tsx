import { useEffect, useState } from "react";
import { api } from "../api";

type Settings = { mask: string; view: string; retention_days: number; screenshots: string };
type Stats = { dry_run: boolean; logs: number; jobs: number; artifacts: number; queue_items: number; tasks: number };

const MASK: Record<string, string> = { off: "выключено", logs: "журналы и ошибки", strict: "журналы и ошибки + ФИО" };

export default function Privacy() {
  const [s, setS] = useState<Settings | null>(null);
  const [text, setText] = useState("Клиент Петрова Анна Сергеевна, паспорт 45 10 123456, тел. +7 916 123-45-67, карта 4276 3800 1234 5679");
  const [masked, setMasked] = useState("");
  const [value, setValue] = useState("");
  const [found, setFound] = useState<Stats | null>(null);
  const [done, setDone] = useState<Stats | null>(null);
  const [err, setErr] = useState<string | null>(null);
  useEffect(() => { api<Settings>("/api/privacy/settings").then(setS).catch((e) => setErr((e as Error).message)); }, []);

  const check = () => api<{ masked: string }>("/api/privacy/check", { method: "POST", json: { text } }).then((r) => setMasked(r.masked)).catch((e) => setErr((e as Error).message));
  const erase = async (dry: boolean) => {
    setErr(null); setDone(null);
    try {
      const r = await api<Stats>("/api/privacy/erase", { method: "POST", json: { value, dry_run: dry } });
      if (dry) setFound(r); else { setDone(r); setFound(null); }
    } catch (e) { setErr((e as Error).message); }
  };
  const total = (x: Stats) => x.logs + x.jobs + x.artifacts + x.queue_items + x.tasks;

  return (
    <div className="page">
      <header className="page-head"><h1>Персональные данные</h1></header>
      <p className="muted lead">Защита ПДн по 152-ФЗ: маскирование в журналах и при просмотре, сроки хранения, удаление данных субъекта по запросу, размытие ПДн на скриншотах. Настройки — переменными окружения оркестратора и роботов.</p>
      {err && <div className="error-box">{err}</div>}
      {s && (
        <div className="cards">
          <div className="card"><div className="muted small">Журналы и ошибки (RPA_PII_MASK)</div>{MASK[s.mask] || s.mask}</div>
          <div className="card"><div className="muted small">Просмотр ниже «Разработчика» (RPA_PII_VIEW)</div>{s.view === "off" ? "без масок" : "с масками"}</div>
          <div className="card"><div className="muted small">Срок хранения (RPA_RETENTION_DAYS)</div>{s.retention_days ? `${s.retention_days} дн.` : "бессрочно"}</div>
          <div className="card"><div className="muted small">Скриншоты браузера (RPA_PII_SCREENSHOTS, на роботе)</div>{s.screenshots === "off" ? "как есть" : "ПДн размываются"}</div>
        </div>
      )}

      <section>
        <h3>Удалить данные субъекта</h3>
        <p className="muted small">Найдёт значение — паспорт, СНИЛС, телефон (в любом формате), e-mail, ФИО — в журналах, входных данных и результатах запусков, элементах очередей и задачах сотрудникам и заменит на «&lt;удалено&gt;». Скриншоты и видео затронутых запусков удаляются. В аудит пишется только отпечаток значения.</p>
        <div className="row">
          <input style={{ flex: 1 }} placeholder="Например: 45 10 123456 или Петрова Анна Сергеевна" value={value} onChange={(e) => { setValue(e.target.value); setFound(null); setDone(null); }} />
          <button className="secondary" disabled={value.trim().length < 3} onClick={() => erase(true)}>Найти</button>
        </div>
        {found && (
          <div className="info-box">
            Найдено: строк журнала {found.logs}, запусков {found.jobs}, скриншотов и видео {found.artifacts}, элементов очередей {found.queue_items}, задач {found.tasks}.
            {total(found) > 0 && <>{" "}<button className="danger small" onClick={() => { if (confirm("Удалить найденные данные субъекта? Отменить нельзя.")) erase(false); }}>Удалить</button></>}
          </div>
        )}
        {done && <div className="info-box">Удалено: строк журнала {done.logs}, запусков {done.jobs}, файлов {done.artifacts}, элементов очередей {done.queue_items}, задач {done.tasks}. Запись в аудите создана.</div>}
      </section>

      <section>
        <h3>Проверить маскирование</h3>
        <textarea rows={3} style={{ width: "100%" }} value={text} onChange={(e) => setText(e.target.value)} />
        <div className="row"><button className="secondary" onClick={check}>Проверить</button></div>
        {masked && <pre className="json">{masked}</pre>}
      </section>
    </div>
  );
}
