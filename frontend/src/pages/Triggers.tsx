import { useState } from "react";
import { api, fmtTime, Process } from "../api";
import { parseValue, usePolling } from "../components";

type Trigger = {
  id: number;
  name: string;
  kind: "webhook" | "file" | "email";
  process_id: number;
  process_name: string | null;
  enabled: boolean;
  config: Record<string, unknown>;
  inputs: Record<string, unknown>;
  tags: string[];
  webhook_path: string | null;
  last_fired_at: string | null;
  last_checked_at: string | null;
  last_error: string | null;
  fired: number;
};

type Draft = { id?: number; name: string; kind: Trigger["kind"]; process_id: number; enabled: boolean; config: Record<string, string>; inputs: string; tags: string };

const KIND_LABEL: Record<string, string> = { webhook: "Вебхук", file: "Новый файл", email: "Новое письмо" };

const FIELDS: Record<string, { key: string; label: string; placeholder: string; help?: string }[]> = {
  webhook: [
    { key: "input_var", label: "Входная переменная для тела запроса", placeholder: "запрос" },
    { key: "secret_name", label: "Секрет для подписи (необязательно)", placeholder: "hook_key", help: "Заголовок X-Signature: sha256=<HMAC-SHA256 тела>" },
  ],
  file: [
    { key: "folder", label: "Папка", placeholder: "\\\\fileserver\\Обмен\\входящие", help: "Должна быть доступна оркестратору и роботам" },
    { key: "pattern", label: "Маска", placeholder: "*.xlsx" },
    { key: "move_to", label: "Переносить в папку (защита от повторов)", placeholder: "\\\\fileserver\\Обмен\\взято" },
    { key: "input_var", label: "Входная переменная с путём", placeholder: "файл" },
    { key: "interval_seconds", label: "Проверять каждые, сек", placeholder: "30" },
  ],
  email: [
    { key: "host", label: "IMAP-сервер", placeholder: "imap.yandex.ru" },
    { key: "port", label: "Порт", placeholder: "993" },
    { key: "username", label: "Ящик", placeholder: "fns@bank.ru" },
    { key: "password_secret", label: "Секрет с паролем", placeholder: "imap_password" },
    { key: "criteria", label: "Критерий IMAP", placeholder: "UNSEEN FROM \"nalog\"" },
    { key: "attachments_dir", label: "Папка для вложений", placeholder: "\\\\fileserver\\ФНС\\входящие" },
    { key: "input_var", label: "Входная переменная с письмом", placeholder: "письмо" },
    { key: "interval_seconds", label: "Проверять каждые, сек", placeholder: "60" },
  ],
};

export default function Triggers() {
  const { data, error, reload } = usePolling(() => api<Trigger[]>("/api/triggers"), 10000);
  const procs = usePolling(() => api<Process[]>("/api/processes"), 0);
  const [draft, setDraft] = useState<Draft | null>(null);
  const [formError, setFormError] = useState<string | null>(null);
  const [note, setNote] = useState<string | null>(null);

  const edit = (t?: Trigger) => {
    setFormError(null);
    setDraft(
      t
        ? { id: t.id, name: t.name, kind: t.kind, process_id: t.process_id, enabled: t.enabled,
            config: Object.fromEntries(Object.entries(t.config).map(([k, v]) => [k, String(v ?? "")])),
            inputs: JSON.stringify(t.inputs || {}), tags: t.tags.join(", ") }
        : { name: "", kind: "file", process_id: procs.data?.[0]?.id || 0, enabled: true, config: {}, inputs: "{}", tags: "" },
    );
  };

  const save = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!draft) return;
    const inputs = parseValue(draft.inputs || "{}");
    if (typeof inputs !== "object" || inputs === null || Array.isArray(inputs)) {
      setFormError("Постоянные входные данные — JSON-объект");
      return;
    }
    const config: Record<string, unknown> = {};
    Object.entries(draft.config).forEach(([k, v]) => {
      if (v.trim()) config[k] = /^\d+$/.test(v.trim()) && (k.endsWith("seconds") || k === "port") ? Number(v) : v.trim();
    });
    try {
      await api(draft.id ? `/api/triggers/${draft.id}` : "/api/triggers", {
        method: draft.id ? "PUT" : "POST",
        json: { name: draft.name, kind: draft.kind, process_id: draft.process_id, enabled: draft.enabled, config, inputs,
                tags: draft.tags.split(",").map((t) => t.trim()).filter(Boolean) },
      });
      setDraft(null);
      reload();
    } catch (err) {
      setFormError((err as Error).message);
    }
  };

  const check = async (t: Trigger) => {
    try {
      const r = await api<Trigger & { created: number }>(`/api/triggers/${t.id}/check`, { method: "POST" });
      setNote(r.last_error ? `«${t.name}»: ${r.last_error}` : `«${t.name}»: создано запусков — ${r.created}`);
      reload();
    } catch (err) {
      setNote((err as Error).message);
    }
  };

  const toggle = async (t: Trigger) => {
    await api(`/api/triggers/${t.id}`, { method: "PUT", json: { ...t, enabled: !t.enabled } });
    reload();
  };

  const remove = async (t: Trigger) => {
    if (!confirm(`Удалить триггер «${t.name}»?`)) return;
    await api(`/api/triggers/${t.id}`, { method: "DELETE" });
    reload();
  };

  const hookUrl = (t: Trigger) => `${window.location.origin}${t.webhook_path}`;

  return (
    <div className="page">
      <header className="page-head">
        <h1>Триггеры</h1>
        <button onClick={() => edit()} disabled={!procs.data?.length}>Новый триггер</button>
      </header>
      <p className="muted lead">
        Запуск процесса по событию: <b>вебхук</b> от CRM, АБС или портала, <b>новый файл</b> в сетевой папке,
        <b> новое письмо</b> в ящике. Расписания по времени — в разделе «Расписания».
      </p>
      {error && <div className="error-box">{error}</div>}
      {note && <div className="info-box" onClick={() => setNote(null)}>{note}</div>}
      {data && data.length === 0 && <div className="empty">Триггеров нет.</div>}
      {data && data.length > 0 && (
        <table className="table">
          <thead>
            <tr><th>Триггер</th><th>Процесс</th><th>Условие</th><th>Срабатываний</th><th>Последнее</th><th /></tr>
          </thead>
          <tbody>
            {data.map((t) => (
              <tr key={t.id} className={t.enabled ? "" : "disabled"}>
                <td><div className="strong">{t.name}</div><span className="tag">{KIND_LABEL[t.kind]}</span></td>
                <td>{t.process_name}</td>
                <td className="small">
                  {t.kind === "webhook" && (
                    <>
                      <code className="break">POST {hookUrl(t)}</code>{" "}
                      <button className="link small" onClick={() => navigator.clipboard?.writeText(hookUrl(t))}>копировать</button>
                    </>
                  )}
                  {t.kind === "file" && <code>{String(t.config.folder)}{t.config.pattern ? ` · ${t.config.pattern}` : ""}</code>}
                  {t.kind === "email" && <code>{String(t.config.username)} · {String(t.config.criteria || "UNSEEN")}</code>}
                  {t.last_error && <div className="error-text">{t.last_error}</div>}
                </td>
                <td>{t.fired}</td>
                <td>{fmtTime(t.last_fired_at)}</td>
                <td className="actions">
                  {t.kind !== "webhook" && <button className="secondary small" onClick={() => check(t)}>Проверить сейчас</button>}
                  <button className="secondary small" onClick={() => toggle(t)}>{t.enabled ? "Выключить" : "Включить"}</button>
                  <button className="secondary small" onClick={() => edit(t)}>Изменить</button>
                  <button className="danger small" onClick={() => remove(t)}>Удалить</button>
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      )}
      <p className="muted small">
        Вебхук: <code>curl -X POST -H "Content-Type: application/json" -d '{"{"}"id": 1{"}"}' &lt;адрес&gt;</code> — тело попадёт во
        входную переменную процесса, параметры строки — в переменную «параметры».
      </p>

      {draft && (
        <div className="modal-backdrop" onClick={() => setDraft(null)}>
          <form className="modal" onSubmit={save} onClick={(e) => e.stopPropagation()}>
            <h3>{draft.id ? "Изменить триггер" : "Новый триггер"}</h3>
            <label className="field"><span>Название</span><input value={draft.name} onChange={(e) => setDraft({ ...draft, name: e.target.value })} /></label>
            <label className="field">
              <span>Событие</span>
              <select value={draft.kind} disabled={!!draft.id} onChange={(e) => setDraft({ ...draft, kind: e.target.value as Draft["kind"], config: {} })}>
                <option value="file">Новый файл в папке</option>
                <option value="email">Новое письмо</option>
                <option value="webhook">Вебхук (HTTP-запрос)</option>
              </select>
            </label>
            <label className="field">
              <span>Процесс</span>
              <select value={draft.process_id} onChange={(e) => setDraft({ ...draft, process_id: Number(e.target.value) })}>
                {(procs.data || []).map((p) => <option key={p.id} value={p.id}>{p.name}</option>)}
              </select>
            </label>
            {FIELDS[draft.kind].map((f) => (
              <label className="field" key={f.key}>
                <span>{f.label}</span>
                <input value={draft.config[f.key] || ""} placeholder={f.placeholder} onChange={(e) => setDraft({ ...draft, config: { ...draft.config, [f.key]: e.target.value } })} />
                {f.help && <small className="muted">{f.help}</small>}
              </label>
            ))}
            <label className="field"><span>Постоянные входные данные (JSON)</span><input className="code" value={draft.inputs} onChange={(e) => setDraft({ ...draft, inputs: e.target.value })} /></label>
            <label className="field"><span>Требуемые метки робота</span><input value={draft.tags} placeholder="os=windows" onChange={(e) => setDraft({ ...draft, tags: e.target.value })} /></label>
            <label className="field checkbox"><input type="checkbox" checked={draft.enabled} onChange={(e) => setDraft({ ...draft, enabled: e.target.checked })} /> Включён</label>
            {formError && <div className="error-box">{formError}</div>}
            <div className="row end">
              <button type="button" className="secondary" onClick={() => setDraft(null)}>Отмена</button>
              <button type="submit" disabled={!draft.name}>Сохранить</button>
            </div>
          </form>
        </div>
      )}
    </div>
  );
}
