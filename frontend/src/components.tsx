import { useEffect, useRef, useState } from "react";
import { api, Definition, Job, Robot, STATUS_LABEL } from "./api";

export function StatusBadge({ status }: { status: string }) {
  return <span className={`badge status-${status}`}>{STATUS_LABEL[status] || status}</span>;
}

/** Повторяет загрузку каждые `ms` миллисекунд, пока компонент на экране. */
export function usePolling<T>(load: () => Promise<T>, ms: number, deps: unknown[] = []) {
  const [data, setData] = useState<T | null>(null);
  const [error, setError] = useState<string | null>(null);
  const loadRef = useRef(load);
  loadRef.current = load;
  useEffect(() => {
    let alive = true;
    let timer: number | undefined;
    const tick = async () => {
      try {
        const d = await loadRef.current();
        if (alive) {
          setData(d);
          setError(null);
        }
      } catch (e) {
        if (alive) setError((e as Error).message);
      }
      if (alive && ms > 0) timer = window.setTimeout(tick, ms);
    };
    tick();
    return () => {
      alive = false;
      window.clearTimeout(timer);
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, deps);
  const reload = async () => {
    try {
      setData(await loadRef.current());
    } catch (e) {
      setError((e as Error).message);
    }
  };
  return { data, error, reload };
}

export function parseValue(raw: string): unknown {
  const t = raw.trim();
  if (t === "") return "";
  try {
    return JSON.parse(t);
  } catch {
    return raw;
  }
}

export function showValue(v: unknown): string {
  if (v === undefined || v === null) return "";
  return typeof v === "string" ? v : JSON.stringify(v);
}

/** Диалог запуска: входные переменные, метки, конкретный робот. */
export function RunDialog({
  processId,
  definition,
  onClose,
  onStarted,
  envs,
  defaultEnv = "auto",
}: {
  processId: number;
  definition?: Definition;
  onClose: () => void;
  onStarted: (job: Job) => void;
  envs?: { dev: number; test?: number | null; prod?: number | null };
  defaultEnv?: "auto" | "dev" | "test" | "prod";
}) {
  const [env, setEnv] = useState<string>(defaultEnv);
  const vars = definition?.variables || [];
  const [inputs, setInputs] = useState<Record<string, string>>(
    Object.fromEntries(vars.map((v) => [v.name, showValue(v.default)])),
  );
  const [tags, setTags] = useState("");
  const [robot, setRobot] = useState("");
  const [robots, setRobots] = useState<Robot[]>([]);
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  useEffect(() => {
    api<Robot[]>("/api/robots").then(setRobots).catch(() => {});
  }, []);

  const submit = async (e: React.FormEvent) => {
    e.preventDefault();
    setBusy(true);
    setError(null);
    try {
      const job = await api<Job>(`/api/processes/${processId}/run`, {
        method: "POST",
        json: {
          inputs: Object.fromEntries(Object.entries(inputs).map(([k, v]) => [k, parseValue(v)])),
          tags: tags.split(",").map((t) => t.trim()).filter(Boolean),
          robot: robot || null,
          env: env === "auto" ? null : env,
        },
      });
      onStarted(job);
    } catch (err) {
      const details = (err as { details?: { errors?: string[] } }).details;
      setError([(err as Error).message, ...(details?.errors || [])].join("\n"));
    } finally {
      setBusy(false);
    }
  };

  return (
    <div className="modal-backdrop" onClick={onClose}>
      <form className="modal" onSubmit={submit} onClick={(e) => e.stopPropagation()}>
        <h3>Запуск процесса</h3>
        {vars.length > 0 && <h4>Входные переменные</h4>}
        {vars.map((v) => (
          <label key={v.name} className="field">
            <span>{v.name}</span>
            <input value={inputs[v.name] ?? ""} onChange={(e) => setInputs({ ...inputs, [v.name]: e.target.value })} />
          </label>
        ))}
        {envs && (envs.test || envs.prod) && (
          <label className="field">
            <span>Окружение</span>
            <select value={env} onChange={(e) => setEnv(e.target.value)}>
              <option value="auto">По умолчанию — {envs.prod ? `прод (v${envs.prod})` : `последняя (v${envs.dev})`}</option>
              <option value="dev">Разработка — последняя версия (v{envs.dev})</option>
              {envs.test && <option value="test">Тест (v{envs.test})</option>}
              {envs.prod && <option value="prod">Прод (v{envs.prod})</option>}
            </select>
          </label>
        )}
        <label className="field">
          <span>Робот</span>
          <select value={robot} onChange={(e) => setRobot(e.target.value)}>
            <option value="">Любой подходящий</option>
            {robots.map((r) => (
              <option key={r.id} value={r.name}>
                {r.name} {r.online ? "" : "(не в сети)"}
              </option>
            ))}
          </select>
        </label>
        <label className="field">
          <span>Требуемые метки</span>
          <input placeholder="например os=linux, web" value={tags} onChange={(e) => setTags(e.target.value)} />
        </label>
        {error && <pre className="error-box">{error}</pre>}
        <div className="row end">
          <button type="button" className="secondary" onClick={onClose}>
            Отмена
          </button>
          <button type="submit" disabled={busy}>
            Запустить
          </button>
        </div>
      </form>
    </div>
  );
}

/** Маскот «Гэби»: робот, у которого глаза — блоки процесса, соединённые ребром, а улыбка — ветка графа. */
export function Logo({ size = 32 }: { size?: number }) {
  return (
    <svg width={size} height={size} viewBox="0 0 64 64" role="img" aria-label="GebRPA" className="logo">
      <defs>
        <linearGradient id="geb-head" x1="0" y1="0" x2="1" y2="1">
          <stop offset="0" stopColor="#6366f1" />
          <stop offset="1" stopColor="#a855f7" />
        </linearGradient>
      </defs>
      <path d="M32 15V8" stroke="#a5b4fc" strokeWidth="3" strokeLinecap="round" />
      <circle cx="32" cy="6.5" r="4" fill="#22d3ee" />
      <rect x="3" y="29" width="6" height="13" rx="3" fill="#818cf8" />
      <rect x="55" y="29" width="6" height="13" rx="3" fill="#818cf8" />
      <rect x="7" y="14" width="50" height="42" rx="15" fill="url(#geb-head)" />
      <rect x="13" y="21" width="38" height="28" rx="10" fill="#0f172a" />
      <rect x="19" y="27" width="9" height="9" rx="2.5" fill="#22d3ee" />
      <rect x="36" y="27" width="9" height="9" rx="2.5" fill="#22d3ee" />
      <path d="M28 31.5h8" stroke="#67e8f9" strokeWidth="2" strokeLinecap="round" />
      <path d="M22 41c6 5 14 5 20 0" stroke="#67e8f9" strokeWidth="2.5" fill="none" strokeLinecap="round" />
      <circle cx="22" cy="41" r="2" fill="#f0abfc" />
      <circle cx="42" cy="41" r="2" fill="#f0abfc" />
    </svg>
  );
}

// ---------------------------------------------------------------- сравнение версий процесса
export type ProcessDiff = {
  added: { id: string; label: string; type: string }[];
  removed: { id: string; label: string; type: string }[];
  changed: { id: string; label: string; type: string; old_label?: string; fields: string[]; params: { name: string; old: unknown; new: unknown }[] }[];
  edges_added: string[];
  edges_removed: string[];
  variables: { added: string[]; removed: string[]; changed: string[] };
  outputs: { added: string[]; removed: string[] };
  settings: string[];
  empty: boolean;
};

const show = (v: unknown) => (v === undefined || v === null ? "—" : typeof v === "string" ? v : JSON.stringify(v));

export function DiffView({ d }: { d: ProcessDiff }) {
  if (d.empty) return <p className="muted">Отличий нет.</p>;
  return (
    <div className="diff">
      {d.added.map((n) => <div key={"a" + n.id} className="diff-row add">+ блок «{n.label}» <span className="muted small">{n.type}</span></div>)}
      {d.removed.map((n) => <div key={"r" + n.id} className="diff-row del">− блок «{n.label}» <span className="muted small">{n.type}</span></div>)}
      {d.changed.map((n) => (
        <div key={"c" + n.id} className="diff-row chg">
          ✎ «{n.label}»{n.fields.includes("label") && n.old_label ? <span className="muted small"> (было «{n.old_label}»)</span> : null}
          {n.fields.includes("type") && <span className="muted small"> · сменился тип блока</span>}
          {n.params.length > 0 && (
            <table className="table compact"><tbody>
              {n.params.map((p) => (
                <tr key={p.name}><td className="code small">{p.name}</td><td className="code small"><s>{show(p.old)}</s></td><td className="code small">{show(p.new)}</td></tr>
              ))}
            </tbody></table>
          )}
        </div>
      ))}
      {d.edges_added.map((e) => <div key={"ea" + e} className="diff-row add small">+ связь {e}</div>)}
      {d.edges_removed.map((e) => <div key={"er" + e} className="diff-row del small">− связь {e}</div>)}
      {(d.variables.added.length > 0 || d.variables.removed.length > 0 || d.variables.changed.length > 0) && (
        <div className="diff-row chg small">Переменные: {[...d.variables.added.map((v) => "+" + v), ...d.variables.removed.map((v) => "−" + v), ...d.variables.changed.map((v) => "✎" + v)].join(", ")}</div>
      )}
      {(d.outputs.added.length > 0 || d.outputs.removed.length > 0) && (
        <div className="diff-row chg small">Выходные: {[...d.outputs.added.map((v) => "+" + v), ...d.outputs.removed.map((v) => "−" + v)].join(", ")}</div>
      )}
      {d.settings.length > 0 && <div className="diff-row chg small">Настройки: {d.settings.join(", ")}</div>}
    </div>
  );
}
