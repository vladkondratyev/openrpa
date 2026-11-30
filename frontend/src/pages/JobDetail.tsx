import { useEffect, useRef, useState } from "react";
import { api, ArtifactInfo, can, duration, fetchBlob, fmtTime, Job, LogLine, Me } from "../api";
import { StatusBadge } from "../components";

const ACTIVE = ["queued", "running"];

type Explain = { source: "ai" | "rules" | "none"; cause: string; fix: string; params: Record<string, unknown> | null; confidence: string;
  node: { id: string; type: string; label: string; params: Record<string, unknown> } | null; ai_error?: string };

function ExplainPanel({ job, me }: { job: Job; me: Me | null }) {
  const [ex, setEx] = useState<Explain | null>(null);
  const [busy, setBusy] = useState(false);
  const [msg, setMsg] = useState<string | null>(null);
  const run = async () => {
    setBusy(true); setMsg(null);
    try { setEx(await api<Explain>(`/api/jobs/${job.id}/explain`, { method: "POST" })); }
    catch (e) { setMsg((e as Error).message); } finally { setBusy(false); }
  };
  const apply = async () => {
    if (!ex?.params) return;
    try {
      const r = await api<{ version: number }>(`/api/jobs/${job.id}/explain/apply`, { method: "POST", json: { params: ex.params } });
      setMsg(`Исправление применено — версия процесса ${r.version}. Запустите процесс снова.`);
    } catch (e) { setMsg((e as Error).message); }
  };
  const show = (v: unknown) => (typeof v === "string" ? v : JSON.stringify(v));
  return (
    <div className="explain">
      {!ex && <button className="small" onClick={run} disabled={busy}>{busy ? "Разбираю…" : "✨ Разобрать ошибку"}</button>}
      {ex && (
        <div className="explain-box">
          <div className="small muted">{ex.source === "ai" ? `Разбор ИИ${ex.confidence ? ` · уверенность ${ex.confidence}` : ""}` : "Разбор по правилам"}{ex.node ? ` · блок «${ex.node.label || ex.node.id}» (${ex.node.type})` : ""}</div>
          <p><b>Причина.</b> {ex.cause}</p>
          <p><b>Что сделать.</b> {ex.fix}</p>
          {ex.params && ex.node && (
            <>
              <table className="table compact">
                <thead><tr><th>Параметр</th><th>Было</th><th>Предлагается</th></tr></thead>
                <tbody>{Object.entries(ex.params).map(([k, v]) => (
                  <tr key={k}><td className="code small">{k}</td><td className="code small"><s>{show(ex.node!.params[k] ?? "")}</s></td><td className="code small">{show(v)}</td></tr>
                ))}</tbody>
              </table>
              {can(me, "developer") && job.process_id && <button className="small" onClick={apply}>Применить исправление (новая версия процесса)</button>}
            </>
          )}
          {ex.ai_error && <div className="muted small">Модель ИИ недоступна: {ex.ai_error}</div>}
        </div>
      )}
      {msg && <div className="info-box small">{msg}</div>}
    </div>
  );
}

export default function JobDetail({ jobId, me }: { jobId: number; me?: Me | null }) {
  const [job, setJob] = useState<Job | null>(null);
  const [logs, setLogs] = useState<LogLine[]>([]);
  const [artifacts, setArtifacts] = useState<ArtifactInfo[]>([]);
  const [fixes, setFixes] = useState<{ id: number; node_id: string; old: string; new: string; reason: string; status: string }[]>([]);
  const [error, setError] = useState<string | null>(null);
  const [showDebug, setShowDebug] = useState(false);
  const lastId = useRef(0);
  const logBox = useRef<HTMLDivElement>(null);

  useEffect(() => {
    let alive = true;
    let timer: number;
    const tick = async () => {
      try {
        const [j, newLogs] = await Promise.all([
          api<Job>(`/api/jobs/${jobId}`),
          api<LogLine[]>(`/api/jobs/${jobId}/logs?after=${lastId.current}`),
        ]);
        if (!alive) return;
        setJob(j);
        if (newLogs.length) {
          lastId.current = newLogs[newLogs.length - 1].id;
          setLogs((l) => [...l, ...newLogs]);
        }
        setArtifacts(await api<ArtifactInfo[]>(`/api/jobs/${jobId}/artifacts`));
        setFixes(await api(`/api/selector-fixes?job_id=${jobId}&status=all`));
        if (ACTIVE.includes(j.status)) timer = window.setTimeout(tick, 1500);
      } catch (e) {
        if (alive) setError((e as Error).message);
      }
    };
    tick();
    return () => {
      alive = false;
      window.clearTimeout(timer);
    };
  }, [jobId]);

  useEffect(() => {
    const el = logBox.current;
    if (el && el.scrollHeight - el.scrollTop - el.clientHeight < 80) el.scrollTop = el.scrollHeight;
  }, [logs]);

  const cancel = async () => setJob(await api<Job>(`/api/jobs/${jobId}/cancel`, { method: "POST" }));

  if (error) return <div className="page"><div className="error-box">{error}</div></div>;
  if (!job) return <div className="page muted">Загрузка…</div>;

  const visible = showDebug ? logs : logs.filter((l) => l.level !== "debug");

  return (
    <div className="page">
      <a href="#/jobs" className="link small">← Запуски</a>
      <header className="page-head">
        <h1>
          Запуск #{job.id}: {job.process_name} <span className="muted">v{job.process_version}</span>{job.environment && job.environment !== "dev" && <span className={`env-badge env-${job.environment}`}>{job.environment === "prod" ? "прод" : "тест"}</span>}
        </h1>
        <StatusBadge status={job.status} />
        {ACTIVE.includes(job.status) && (
          <button className="danger" onClick={cancel} disabled={job.cancel_requested}>
            {job.cancel_requested ? "Останавливается…" : "Остановить"}
          </button>
        )}
      </header>

      <div className="cards">
        <div className="card"><div className="muted small">Робот</div>{job.executed_by || "—"}</div>
        <div className="card"><div className="muted small">Создан</div>{fmtTime(job.created_at)}</div>
        <div className="card"><div className="muted small">Начат</div>{fmtTime(job.started_at)}</div>
        <div className="card"><div className="muted small">Длительность</div>{duration(job.started_at, job.finished_at)}</div>
      </div>

      {job.error && (
        <div className="error-box">
          <strong>Ошибка</strong>
          {job.failed_node && job.process_id && (
            <a className="link small" href={`#/designer/${job.process_id}?node=${encodeURIComponent(job.failed_node)}`}>
              {" "}показать блок в дизайнере
            </a>
          )}
          <pre>{job.error}</pre>
          {job.status === "failed" && <ExplainPanel job={job} me={me ?? null} />}
        </div>
      )}

      <div className="grid2">
        <section>
          <h3>Входные данные</h3>
          <pre className="json">{JSON.stringify(job.inputs, null, 2)}</pre>
        </section>
        <section>
          <h3>Результат</h3>
          <pre className="json">{JSON.stringify(job.outputs, null, 2)}</pre>
        </section>
      </div>

      {fixes.length > 0 && (
        <section>
          <h3>Самовосстановление селекторов</h3>
          <p className="muted small">Робот не нашёл элементы по старым селекторам и подобрал новые. Применить исправления можно в дизайнере процесса.</p>
          <table className="table compact">
            <tbody>
              {fixes.map((f) => (
                <tr key={f.id}>
                  <td>{job?.process_id ? <a href={`#/designer/${job.process_id}?node=${f.node_id}`}>{f.node_id}</a> : f.node_id}</td>
                  <td className="code small"><s>{f.old}</s> → {f.new}</td>
                  <td className="small">{f.reason}</td>
                  <td className="small">{({ new: "ожидает", applied: "применено", dismissed: "отклонено" } as Record<string, string>)[f.status]}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </section>
      )}

      {artifacts.some((a) => a.content_type.startsWith("video/")) && (
        <section>
          <h3>Видеозапись</h3>
          <div className="videos">
            {artifacts.filter((a) => a.content_type.startsWith("video/")).map((a) => <ArtifactVideo key={a.id} a={a} />)}
          </div>
        </section>
      )}

      {artifacts.some((a) => !a.content_type.startsWith("video/")) && (
        <section>
          <h3>Скриншоты и файлы</h3>
          <div className="artifacts">
            {artifacts.filter((a) => !a.content_type.startsWith("video/")).map((a) => <ArtifactThumb key={a.id} a={a} />)}
          </div>
        </section>
      )}

      <section>
        <div className="row">
          <h3>Журнал</h3>
          <span className="spacer" />
          <label className="checkbox small">
            <input type="checkbox" checked={showDebug} onChange={(e) => setShowDebug(e.target.checked)} /> отладка
          </label>
        </div>
        <div className="log" ref={logBox}>
          {visible.length === 0 && <div className="muted">Записей пока нет.</div>}
          {visible.map((l) => (
            <div key={l.id} className={`log-line lvl-${l.level}`}>
              <span className="log-ts">{new Date(l.ts).toLocaleTimeString("ru-RU")}</span>
              <span className="log-node">{l.node_id || ""}</span>
              <span className="log-msg">{l.message}</span>
            </div>
          ))}
        </div>
      </section>
    </div>
  );
}

function ArtifactVideo({ a }: { a: ArtifactInfo }) {
  const [url, setUrl] = useState<string | null>(null);
  useEffect(() => {
    let u: string | null = null;
    fetchBlob(`/api/artifacts/${a.id}`).then((x) => setUrl((u = x))).catch(() => {});
    return () => {
      if (u) URL.revokeObjectURL(u);
    };
  }, [a.id]);
  return (
    <figure className="video">
      {url ? <video src={url} controls preload="metadata" /> : <div className="file">загрузка…</div>}
      <figcaption className="muted small">
        {a.name}{a.node_id ? ` · блок ${a.node_id}` : ""} · {url && <a href={url} download={a.name}>скачать</a>}
      </figcaption>
    </figure>
  );
}

function ArtifactThumb({ a }: { a: ArtifactInfo }) {
  const [url, setUrl] = useState<string | null>(null);
  useEffect(() => {
    let u: string | null = null;
    fetchBlob(`/api/artifacts/${a.id}`).then((x) => setUrl((u = x))).catch(() => {});
    return () => {
      if (u) URL.revokeObjectURL(u);
    };
  }, [a.id]);
  return (
    <a className="artifact" href={url || undefined} target="_blank" rel="noreferrer" download={a.content_type.startsWith("image/") ? undefined : a.name}>
      {url && a.content_type.startsWith("image/") ? <img src={url} alt={a.name} /> : <div className="file">{a.name}</div>}
      <div className="muted small">{a.name}{a.node_id ? ` · ${a.node_id}` : ""}</div>
    </a>
  );
}
