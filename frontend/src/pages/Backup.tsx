import { useState } from "react";
import { api, getToken } from "../api";

type Res = { dry_run: boolean; source: { app_version: string; created_at: string; created_by: string; secrets: string };
  result: Record<string, { created: number; updated: number; skipped: number }> };
const NAMES: Record<string, string> = { processes: "Процессы", schedules: "Расписания", triggers: "Триггеры", queues: "Очереди",
  secrets: "Секреты", ai_connections: "Модели ИИ", ocr_templates: "OCR-шаблоны", block_packages: "Пакеты блоков", users: "Пользователи" };

export default function Backup() {
  const [pass, setPass] = useState("");
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState<string | null>(null);
  const [file, setFile] = useState<File | null>(null);
  const [rpass, setRpass] = useState("");
  const [overwrite, setOverwrite] = useState(false);
  const [res, setRes] = useState<Res | null>(null);

  const download = async () => {
    setBusy(true); setErr(null);
    try {
      const r = await fetch("/api/backup", { method: "POST", headers: { "Content-Type": "application/json", ...authHeader() }, body: JSON.stringify({ passphrase: pass }) });
      if (!r.ok) throw new Error((await r.json()).detail || "Ошибка");
      const url = URL.createObjectURL(await r.blob());
      const a = document.createElement("a"); a.href = url;
      a.download = (r.headers.get("content-disposition") || "").match(/filename="(.+)"/)?.[1] || "gebrpa-backup.zip"; a.click();
    } catch (e) { setErr((e as Error).message); } finally { setBusy(false); }
  };
  const restore = async (dry: boolean) => {
    if (!file) return;
    setBusy(true); setErr(null);
    try {
      const b64 = await new Promise<string>((ok, bad) => { const fr = new FileReader(); fr.onload = () => ok(String(fr.result).split(",")[1]); fr.onerror = bad; fr.readAsDataURL(file); });
      setRes(await api<Res>("/api/restore", { method: "POST", json: { archive_b64: b64, passphrase: rpass, overwrite_secrets: overwrite, dry_run: dry } }));
    } catch (e) { setErr((e as Error).message); } finally { setBusy(false); }
  };
  return (
    <div className="page">
      <header className="page-head"><h1>Резервная копия</h1></header>
      <p className="muted lead">Процессы со всеми версиями и выкладками, расписания, триггеры (адреса вебхуков сохраняются), очереди, секреты, модели ИИ, OCR-шаблоны, пакеты блоков и пользователи — одним архивом. Запуски, журналы и элементы очередей не входят. Из командной строки: <code>python -m orchestrator backup</code> / <code>restore</code>.</p>
      {err && <div className="error-box" onClick={() => setErr(null)}>{err}</div>}
      <section>
        <h3>Сохранить</h3>
        <label className="field"><span>Пароль архива — им шифруются секреты (не короче 10 символов; без пароля секреты не сохраняются)</span>
          <input type="password" value={pass} onChange={(e) => setPass(e.target.value)} autoComplete="new-password" /></label>
        <button onClick={download} disabled={busy || (pass.length > 0 && pass.length < 10)}>⬇ Скачать резервную копию</button>
      </section>
      <section>
        <h3>Восстановить или перенести на другой сервер</h3>
        <p className="muted small">Ничего не удаляется: процесс с тем же именем получает новую версию, остальное создаётся, если его нет. Пользователи не перезаписываются. Сначала посмотрите, что будет сделано.</p>
        <input type="file" accept=".zip" onChange={(e) => { setFile(e.target.files?.[0] || null); setRes(null); }} />
        <label className="field"><span>Пароль архива</span><input type="password" value={rpass} onChange={(e) => setRpass(e.target.value)} /></label>
        <label className="small"><input type="checkbox" checked={overwrite} onChange={(e) => setOverwrite(e.target.checked)} /> перезаписать существующие секреты</label>
        <div className="row">
          <button className="secondary" disabled={!file || busy} onClick={() => restore(true)}>Проверить</button>
          <button disabled={!file || busy || !res?.dry_run} onClick={() => { if (confirm("Восстановить из резервной копии?")) restore(false); }}>Восстановить</button>
        </div>
        {res && (
          <div className="info-box">
            <div className="small">{res.dry_run ? "Проверка (ничего не изменено)" : "Восстановлено"} · архив от {res.source.created_at?.slice(0, 16).replace("T", " ")} · GebRPA {res.source.app_version} · секреты: {res.source.secrets === "encrypted" ? "есть" : res.source.secrets === "none" ? "нет" : "не сохранялись (архив без пароля)"}</div>
            <table className="table compact"><thead><tr><th /><th>Создать</th><th>Обновить</th><th>Пропустить</th></tr></thead>
              <tbody>{Object.entries(res.result).map(([k, v]) => (<tr key={k}><td>{NAMES[k] || k}</td><td>{v.created}</td><td>{v.updated}</td><td>{v.skipped}</td></tr>))}</tbody></table>
          </div>
        )}
      </section>
    </div>
  );
}

function authHeader(): Record<string, string> {
  const t = getToken();
  return t ? { Authorization: `Bearer ${t}` } : {};
}
