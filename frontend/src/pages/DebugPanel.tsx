import { useEffect, useRef, useState } from "react";
import { api, Definition } from "../api";
import { parseValue, showValue } from "../components";

export type DebugState = {
  id: string;
  status: "waiting" | "running" | "paused" | "success" | "failed" | "cancelled";
  remote?: boolean;
  robot?: string;
  robot_online?: boolean;
  node: string | null;
  breakpoints: string[];
  variables: Record<string, unknown>;
  trace: { node: string; handle: string | null; error: string | null; ms: number }[];
  logs: { ts: number; level: string; node: string | null; message: string }[];
  log_count: number;
  error: string | null;
  failed_node: string | null;
  outputs: Record<string, unknown>;
  selector_fixes: { node: string; old: string; new: string; reason: string }[];
};

export type TestCase = {
  name: string;
  inputs?: Record<string, unknown>;
  mocks?: Record<string, unknown>;
  sandbox?: Record<string, boolean>;
  expect?: { status?: string; outputs?: Record<string, unknown>; visited?: string[]; not_visited?: string[] };
};

type TestReport = {
  passed: boolean;
  errors?: string[];
  coverage: number;
  not_covered: string[];
  results: { name: string; passed: boolean; failures: string[]; status: string; error: string | null; coverage: number }[];
};

const STATUS: Record<string, string> = { waiting: "ждёт робота", running: "выполняется", paused: "пауза", success: "завершён успешно", failed: "ошибка", cancelled: "остановлен" };

export function DebugPanel({
  processId, definition, breakpoints, onState, onClose, onSaveTest,
}: {
  processId: number;
  definition: () => Definition;
  breakpoints: string[];
  onState: (s: DebugState | null) => void;
  onClose: () => void;
  onSaveTest: (t: TestCase) => void;
}) {
  const def0 = definition();
  const [inputs, setInputs] = useState(() => JSON.stringify(Object.fromEntries(def0.variables.filter((v) => v.name).map((v) => [v.name, v.default])), null, 1));
  const [external, setExternal] = useState(true);
  const [files, setFiles] = useState(true);
  const [step, setStep] = useState(false);
  const [state, setState] = useState<DebugState | null>(null);
  const [err, setErr] = useState<string | null>(null);
  const [watch, setWatch] = useState("");
  const [watchResult, setWatchResult] = useState<string | null>(null);
  const [tab, setTab] = useState<"vars" | "logs">("vars");
  const startedWith = useRef<{ inputs: Record<string, unknown>; sandbox: Record<string, boolean> } | null>(null);
  const live = state && (state.status === "running" || state.status === "paused" || state.status === "waiting");
  const [where, setWhere] = useState("");  // "" — сервер оркестратора, иначе имя робота
  const [robots, setRobots] = useState<{ name: string; online: boolean; os: string; current_job_id: number | null }[]>([]);
  useEffect(() => {
    api<{ name: string; online: boolean; os: string; current_job_id: number | null }[]>("/api/robots")
      .then((r) => setRobots(r.filter((x) => x.online))).catch(() => {});
  }, []);

  const update = (s: DebugState) => {
    setState(s);
    onState(s);
  };

  useEffect(() => {
    if (!state || !live) return;
    const t = window.setTimeout(async () => {
      try {
        update(await api<DebugState>(`/api/debug/${state.id}`));
      } catch (e) {
        setErr((e as Error).message);
      }
    }, state.status === "paused" ? 1500 : 400);
    return () => window.clearTimeout(t);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [state]);

  // точки останова, изменённые на холсте во время сессии
  useEffect(() => {
    if (state && live) api(`/api/debug/${state.id}/command`, { method: "POST", json: { action: "breakpoints", breakpoints } }).catch(() => {});
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [breakpoints.join(",")]);

  const start = async () => {
    setErr(null);
    const parsed = parseValue(inputs || "{}");
    if (typeof parsed !== "object" || parsed === null || Array.isArray(parsed)) {
      setErr("Входные данные — JSON-объект");
      return;
    }
    const sandbox = { external, files };
    startedWith.current = { inputs: parsed as Record<string, unknown>, sandbox };
    try {
      update(await api<DebugState>("/api/debug", { method: "POST", json: { definition: definition(), inputs: parsed, breakpoints, step, sandbox, process_id: processId, robot: where || null } }));
    } catch (e) {
      setErr((e as Error).message);
    }
  };

  const command = async (action: string) => {
    if (!state) return;
    try {
      update(await api<DebugState>(`/api/debug/${state.id}/command`, { method: "POST", json: { action } }));
    } catch (e) {
      setErr((e as Error).message);
    }
  };

  const evaluate = async () => {
    if (!state || !watch.trim()) return;
    const r = await api<{ ok: boolean; value?: unknown; error?: string }>(`/api/debug/${state.id}/eval`, { method: "POST", json: { expression: watch } });
    setWatchResult(r.ok ? showValue(r.value) : `⚠ ${r.error}`);
  };

  const setVar = async (name: string, raw: string) => {
    if (!state) return;
    try {
      update(await api<DebugState>(`/api/debug/${state.id}/variables`, { method: "POST", json: { name, value: parseValue(raw) } }));
    } catch (e) {
      setErr((e as Error).message);
    }
  };

  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      if (state?.status !== "paused") return;
      if (e.key === "F8") { e.preventDefault(); command("continue"); }
      if (e.key === "F10") { e.preventDefault(); command("step"); }
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  });

  const saveAsTest = () => {
    if (!state || !startedWith.current) return;
    const name = prompt("Название теста", `Проверка от ${new Date().toLocaleDateString("ru-RU")}`);
    if (!name) return;
    onSaveTest({ name, inputs: startedWith.current.inputs, sandbox: startedWith.current.sandbox,
                 expect: { status: state.status, outputs: state.outputs } });
  };

  return (
    <div className="debug-panel">
      <div className="debug-head">
        <strong>🐞 Отладка</strong>
        {state && <span className={`badge status-${state.status === "paused" ? "queued" : state.status}`}>{STATUS[state.status]}{state.node && live ? ` · ${state.node}` : ""}</span>}
        <span className="spacer" />
        {state?.remote && <span className="muted small">на роботе {state.robot}</span>}
        {!live && (
          <>
            <select className="small" value={where} onChange={(e) => setWhere(e.target.value)} title="Где выполнять процесс под отладчиком">
              <option value="">на сервере</option>
              {robots.map((r) => (
                <option key={r.name} value={r.name}>на роботе {r.name}{r.current_job_id ? " (занят)" : ""}</option>
              ))}
            </select>
            <label className="checkbox small" title="HTTP, почта, 1С, ИИ, web, desktop, очереди и т.п. не вызываются: блоки возвращают заглушки"><input type="checkbox" checked={external} onChange={(e) => setExternal(e.target.checked)} /> Заглушки внешних систем</label>
            <label className="checkbox small" title="Перемещение, удаление и запись файлов не выполняются"><input type="checkbox" checked={files} onChange={(e) => setFiles(e.target.checked)} /> Не менять файлы</label>
            <label className="checkbox small"><input type="checkbox" checked={step} onChange={(e) => setStep(e.target.checked)} /> Пошагово с начала</label>
            <button className="small" onClick={start}>▶ {state ? "Заново" : "Начать"}</button>
          </>
        )}
        {state?.status === "paused" && (
          <>
            <button className="small" onClick={() => command("continue")} title="F8">▶ Продолжить</button>
            <button className="secondary small" onClick={() => command("step")} title="F10">⤼ Шаг</button>
          </>
        )}
        {live && <button className="danger small" onClick={() => command("stop")}>■ Стоп</button>}
        {state && !live && <button className="secondary small" onClick={saveAsTest}>Сохранить как тест</button>}
        <button className="link" onClick={() => { onState(null); onClose(); }} title="Закрыть">✕</button>
      </div>
      {err && <div className="error-box">{err}</div>}
      {!state && (
        <div className="debug-body">
          <label className="field debug-inputs">
            <span>Входные данные (JSON)</span>
            <textarea className="code" rows={4} value={inputs} onChange={(e) => setInputs(e.target.value)} />
          </label>
          <p className="muted small">
            {where
              ? `Процесс выполнится на роботе ${where} — с его окнами, 1С, Citrix и сетевыми папками. Если робот занят, отладка начнётся после текущего запуска.`
              : "Отладка идёт на сервере оркестратора. Для окон, 1С и Citrix выберите робота."}{" "}
            Точка останова — галочка в свойствах блока (красная точка на холсте).
            Для блока можно задать свою заглушку: выход и значения переменных.
          </p>
        </div>
      )}
      {state && (
        <div className="debug-body">
          {state.error && <div className="error-box">{state.failed_node && <b>{state.failed_node}: </b>}{state.error}</div>}
          {state.selector_fixes.length > 0 && (
            <div className="info-box">Самовосстановление: {state.selector_fixes.map((f) => `${f.node}: ${f.old} → ${f.new}`).join("; ")}</div>
          )}
          <div className="tabs-inline">
            <button className={tab === "vars" ? "on" : ""} onClick={() => setTab("vars")}>Переменные ({Object.keys(state.variables).length})</button>
            <button className={tab === "logs" ? "on" : ""} onClick={() => setTab("logs")}>Журнал ({state.log_count})</button>
          </div>
          {tab === "vars" ? (
            <div className="debug-vars">
              <table className="table compact">
                <tbody>
                  {Object.entries(state.variables).map(([k, v]) => (
                    <VarRow key={k} name={k} value={v} editable={state.status === "paused"} onSave={(raw) => setVar(k, raw)} />
                  ))}
                </tbody>
              </table>
              {live && (
                <div className="row">
                  <input className="code" placeholder="выражение, например len(строки) или row['Сумма'] * 2" value={watch} onChange={(e) => setWatch(e.target.value)} onKeyDown={(e) => e.key === "Enter" && evaluate()} />
                  <button className="secondary small" onClick={evaluate}>Вычислить</button>
                </div>
              )}
              {watchResult !== null && <pre className="code small">{watchResult}</pre>}
              {!live && Object.keys(state.outputs).length > 0 && <div className="small">Итог: <code>{showValue(state.outputs)}</code></div>}
            </div>
          ) : (
            <div className="debug-logs">
              {state.logs.slice(-300).map((l, i) => (
                <div key={i} className={`log-line level-${l.level}`}><span className="muted">{l.node || "—"}</span> {l.message}</div>
              ))}
            </div>
          )}
        </div>
      )}
    </div>
  );
}

function VarRow({ name, value, editable, onSave }: { name: string; value: unknown; editable: boolean; onSave: (raw: string) => void }) {
  const [edit, setEdit] = useState<string | null>(null);
  const text = showValue(value);
  return (
    <tr>
      <td className="strong code">{name}</td>
      <td className="code var-value">
        {edit === null ? (
          <span onDoubleClick={() => editable && setEdit(text)} title={editable ? "Двойной щелчок — изменить" : ""}>{text.length > 300 ? text.slice(0, 300) + "…" : text}</span>
        ) : (
          <input autoFocus value={edit} onChange={(e) => setEdit(e.target.value)} onBlur={() => setEdit(null)}
                 onKeyDown={(e) => { if (e.key === "Enter") { onSave(edit); setEdit(null); } if (e.key === "Escape") setEdit(null); }} />
        )}
      </td>
    </tr>
  );
}

export function TestsSection({ processId, tests, onChange, beforeRun }: {
  processId: number; tests: TestCase[]; onChange: (t: TestCase[]) => void; beforeRun: () => Promise<Definition | null>;
}) {
  const [report, setReport] = useState<TestReport | null>(null);
  const [busy, setBusy] = useState(false);
  const run = async () => {
    const definition = await beforeRun();
    if (!definition) return;
    setBusy(true);
    try {
      setReport(await api<TestReport>(`/api/processes/${processId}/test`, { method: "POST", json: { definition } }));
    } finally {
      setBusy(false);
    }
  };
  return (
    <>
      <h4>Тесты процесса</h4>
      <p className="muted small">
        Пробные запуски с заглушками и проверкой итога. Создайте тест кнопкой «Сохранить как тест» в отладке. В CI:
        <code> python -m rpa_robot test процесс.json</code>
      </p>
      {tests.map((t, i) => {
        const r = report?.results.find((x) => x.name === t.name);
        return (
          <div key={i} className="row small test-row">
            <span>{r ? (r.passed ? "✅" : "❌") : "•"}</span>
            <span className="strong">{t.name}</span>
            <button className="link small" onClick={() => onChange(tests.filter((_, j) => j !== i))}>удалить</button>
            {r && !r.passed && <div className="error-text small">{r.failures.join("; ")}</div>}
          </div>
        );
      })}
      <button className="secondary small" onClick={run} disabled={busy}>{busy ? "Выполняю…" : tests.length ? "▶ Запустить тесты" : "▶ Пробный запуск"}</button>
      {report && (
        <div className={report.passed ? "info-box small" : "error-box small"}>
          {report.errors?.length ? report.errors.join("; ") : <>
            {report.passed ? "Все тесты прошли" : "Есть падения"} · покрытие блоков {Math.round(report.coverage * 100)}%
            {report.not_covered.length > 0 && <> · не выполнялись: {report.not_covered.join(", ")}</>}
            {!tests.length && report.results[0] && !report.results[0].passed && <> · {report.results[0].failures.join("; ")}</>}
          </>}
        </div>
      )}
    </>
  );
}
