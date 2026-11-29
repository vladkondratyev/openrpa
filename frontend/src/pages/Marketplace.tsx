import { useState } from "react";
import { api, can, Me } from "../api";
import { usePolling } from "../components";

type Entry = {
  name: string; version: string; title: string; description: string; author?: string; license?: string; category?: string;
  url: string; sha256: string; requirements?: string[]; blocks: { type: string; title: string }[]; homepage?: string;
  installed_version: string | null; update: boolean; enabled: boolean | null;
};
type Catalog = { index: string; error: string | null; packages: Entry[] };
type Installed = {
  name: string; version: string; title: string; description: string; source: string; sha256: string; blocks: string[];
  enabled: boolean; error: string | null; installed_by: string; installed_at: string | null; requirements: string[];
};

export default function Marketplace({ me }: { me: Me | null }) {
  const admin = can(me, "admin");
  const [tab, setTab] = useState<"catalog" | "installed">("catalog");
  const cat = usePolling(() => api<Catalog>("/api/marketplace"), 0);
  const inst = usePolling(() => api<Installed[]>("/api/packages"), 0);
  const [busy, setBusy] = useState<string | null>(null);
  const [err, setErr] = useState<string | null>(null);
  const [code, setCode] = useState<{ name: string; code: string } | null>(null);
  const [upload, setUpload] = useState<{ name: string; version: string; code: string } | null>(null);

  const reload = () => { cat.reload(); inst.reload(); };
  const act = async (key: string, fn: () => Promise<unknown>) => {
    setErr(null); setBusy(key);
    try { await fn(); reload(); } catch (e) { setErr((e as Error).message); } finally { setBusy(null); }
  };
  const install = (p: Entry) => act(p.name, () => api("/api/packages/install", { method: "POST", json: { name: p.name } }));
  const toggle = (p: Installed) => act(p.name, () => api(`/api/packages/${p.name}`, { method: "PATCH", json: { enabled: !p.enabled } }));
  const remove = (p: Installed) => {
    if (!confirm(`Удалить пакет ${p.name}? Процессы с его блоками перестанут проходить проверку.`)) return;
    act(p.name, () => api(`/api/packages/${p.name}`, { method: "DELETE" }));
  };
  const showCode = async (name: string) => setCode({ name, code: (await api<{ code: string }>(`/api/packages/${name}`)).code });
  const readFile = (f: File | undefined) => {
    if (!f) return;
    f.text().then((text) => setUpload({ name: f.name.replace(/\.py$/, "").toLowerCase().replace(/[^a-z0-9_]/g, "_"), version: "", code: text }));
  };
  const sendUpload = (e: React.FormEvent) => {
    e.preventDefault();
    if (!upload) return;
    act("upload", async () => { await api("/api/packages/upload", { method: "POST", json: upload }); setUpload(null); setTab("installed"); });
  };

  return (
    <div className="page">
      <header className="page-head">
        <h1>Маркетплейс блоков</h1>
        {admin && (
          <label className="button secondary">
            Загрузить пакет (.py)
            <input type="file" accept=".py" hidden onChange={(e) => readFile(e.target.files?.[0])} />
          </label>
        )}
      </header>
      <p className="muted lead">
        Пакеты новых блоков для дизайнера. После установки блоки появляются в палитре, а роботы получают пакет сами —
        с проверкой контрольной суммы. <b>Пакет — это код</b>, который выполняется на оркестраторе и роботах:
        ставьте только пакеты из доверенного каталога и проверяйте исходный код. Устанавливает администратор, всё пишется в аудит.
      </p>
      <div className="tabs-inline">
        <button className={tab === "catalog" ? "on" : ""} onClick={() => setTab("catalog")}>Каталог ({cat.data?.packages.length ?? 0})</button>
        <button className={tab === "installed" ? "on" : ""} onClick={() => setTab("installed")}>Установленные ({inst.data?.length ?? 0})</button>
      </div>
      {err && <div className="error-box">{err}</div>}
      {tab === "catalog" && (
        <>
          {cat.data?.error && <div className="error-box">{cat.data.error}</div>}
          <div className="cards market">
            {(cat.data?.packages || []).map((p) => (
              <div key={p.name} className="card market-card">
                <div className="row">
                  {p.category && <span className="badge">{p.category}</span>}
                  <span className="muted small">v{p.version}{p.license ? ` · ${p.license}` : ""}{p.author ? ` · ${p.author}` : ""}</span>
                  <span className="spacer" />
                  {p.installed_version && !p.update && <span className="badge status-success">установлен</span>}
                  {p.update && <span className="badge status-queued">обновление {p.installed_version} → {p.version}</span>}
                </div>
                <h3>{p.title}</h3>
                <p className="small">{p.description}</p>
                <div className="chips">{p.blocks.map((b) => <span key={b.type} className="chip" title={b.type}>{b.title}</span>)}</div>
                {p.requirements && p.requirements.length > 0 && (
                  <div className="small muted">На роботах нужно: <code>pip install {p.requirements.join(" ")}</code></div>
                )}
                <div className="small muted code" title="SHA-256">sha256 {p.sha256.slice(0, 16)}…</div>
                {admin && (!p.installed_version || p.update) && (
                  <div className="row end">
                    <button className="small" disabled={busy === p.name} onClick={() => install(p)}>
                      {busy === p.name ? "Устанавливаю…" : p.update ? "Обновить" : "Установить"}
                    </button>
                  </div>
                )}
              </div>
            ))}
          </div>
          <div className="muted small">Каталог: <code>{cat.data?.index}</code> — свой корпоративный каталог задаётся переменной RPA_MARKETPLACE_URL.</div>
        </>
      )}
      {tab === "installed" && (
        <table className="table">
          <thead><tr><th>Пакет</th><th>Версия</th><th>Блоки</th><th>Источник</th><th>Установил</th><th /></tr></thead>
          <tbody>
            {(inst.data || []).map((p) => (
              <tr key={p.name} className={p.enabled ? "" : "muted"}>
                <td><b>{p.title || p.name}</b><div className="code small muted">{p.name}</div>{p.error && <div className="error-box small">{p.error}</div>}</td>
                <td>{p.version || "—"}</td>
                <td className="small code">{p.blocks.join(", ")}</td>
                <td className="small">{p.source === "upload" ? "загружен вручную" : "каталог"}</td>
                <td className="small">{p.installed_by}<div className="muted">{p.installed_at ? new Date(p.installed_at).toLocaleString("ru-RU") : ""}</div></td>
                <td className="row end">
                  <button className="secondary small" onClick={() => showCode(p.name)}>Код</button>
                  {admin && <button className="secondary small" disabled={busy === p.name} onClick={() => toggle(p)}>{p.enabled ? "Выключить" : "Включить"}</button>}
                  {admin && <button className="danger small" disabled={busy === p.name} onClick={() => remove(p)}>Удалить</button>}
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      )}
      {tab === "installed" && inst.data && inst.data.length === 0 && <div className="empty">Пакетов нет — установите из каталога.</div>}
      {code && (
        <div className="modal-backdrop" onClick={() => setCode(null)}>
          <div className="modal wide" onClick={(e) => e.stopPropagation()}>
            <h3>Исходный код пакета {code.name}</h3>
            <pre className="code package-code">{code.code}</pre>
            <div className="row end"><button className="secondary" onClick={() => setCode(null)}>Закрыть</button></div>
          </div>
        </div>
      )}
      {upload && (
        <div className="modal-backdrop" onClick={() => setUpload(null)}>
          <form className="modal wide" onSubmit={sendUpload} onClick={(e) => e.stopPropagation()}>
            <h3>Загрузить пакет блоков</h3>
            <label className="field"><span>Имя пакета (типы блоков начинаются с «имя.»)</span>
              <input value={upload.name} onChange={(e) => setUpload({ ...upload, name: e.target.value })} /></label>
            <label className="field"><span>Версия</span><input value={upload.version} onChange={(e) => setUpload({ ...upload, version: e.target.value })} /></label>
            <pre className="code package-code">{upload.code}</pre>
            <p className="muted small">Проверьте код: он будет выполнен на оркестраторе и на всех роботах.</p>
            <div className="row end">
              <button type="button" className="secondary" onClick={() => setUpload(null)}>Отмена</button>
              <button type="submit" disabled={busy === "upload"}>Установить</button>
            </div>
          </form>
        </div>
      )}
    </div>
  );
}
