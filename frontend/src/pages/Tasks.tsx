import { useEffect, useState } from "react";
import { api, fetchBlob, fmtTime, Me } from "../api";
import { navigate } from "../App";
import { usePolling } from "../components";

type TaskField = { name: string; label: string; type: string; required?: boolean; options?: string[] };
type TaskBrief = {
  id: number; title: string; status: string; decision: string | null; priority: number; assignee_role: string;
  assignee_user: string | null; process_name: string; job_id: number | null; created_at: string; due_at: string | null;
  completed_at: string | null; completed_by: string | null; overdue: boolean;
};
type TaskFull = TaskBrief & {
  description: string; form: TaskField[]; data: Record<string, unknown>; decisions: string[];
  result: Record<string, unknown> | null; comment: string; files: { id: number; name: string; content_type: string }[];
  completed_job_id: number | null;
};

const STATUS: Record<string, string> = { pending: "Ожидает", done: "Выполнена", expired: "Просрочена", cancelled: "Отменена" };

export default function Tasks({ me, taskId }: { me: Me | null; taskId?: number }) {
  const [status, setStatus] = useState("pending");
  const [mine, setMine] = useState(true);
  const { data, error, reload } = usePolling(() => api<TaskBrief[]>(`/api/tasks?status=${status}&mine=${mine}`), 5000, [status, mine]);
  if (taskId) return <TaskView id={taskId} me={me} onDone={() => { reload(); navigate("/tasks"); }} />;
  return (
    <div className="page">
      <header className="page-head"><h1>Задачи</h1></header>
      <p className="muted lead">
        Шаги процессов, где нужен человек: проверить распознанный документ, согласовать платёж, ввести недостающие данные.
        Робот ждёт решения или запускает следующий процесс, когда задачу закроют.
      </p>
      <div className="row filters">
        <div className="tabs-inline">
          {["pending", "done", "expired", "all"].map((s) => (
            <button key={s} className={status === s ? "on" : ""} onClick={() => setStatus(s)}>{s === "all" ? "Все" : STATUS[s]}</button>
          ))}
        </div>
        <label className="checkbox small"><input type="checkbox" checked={mine} onChange={(e) => setMine(e.target.checked)} /> Только мне доступные</label>
      </div>
      {error && <div className="error-box">{error}</div>}
      {data && data.length === 0 && <div className="empty">{status === "pending" ? "Задач нет — роботы справляются сами." : "Пусто."}</div>}
      {data && data.length > 0 && (
        <table className="table clickable">
          <thead><tr><th>#</th><th>Задача</th><th>Процесс</th><th>Кому</th><th>Создана</th><th>Срок</th><th>Статус</th></tr></thead>
          <tbody>
            {data.map((t) => (
              <tr key={t.id} onClick={() => navigate(`/tasks/${t.id}`)} className={t.overdue ? "overdue" : ""}>
                <td>{t.id}</td>
                <td className="strong">{t.priority > 0 && <span className="badge status-failed">!</span>} {t.title}</td>
                <td>{t.process_name || "—"}</td>
                <td>{t.assignee_user || roleName(t.assignee_role)}</td>
                <td>{fmtTime(t.created_at)}</td>
                <td>{t.due_at ? fmtTime(t.due_at) : "—"}</td>
                <td>{STATUS[t.status] || t.status}{t.decision ? ` · ${t.decision}` : ""}</td>
              </tr>
            ))}
          </tbody>
        </table>
      )}
    </div>
  );
}

function roleName(r: string) {
  return ({ operator: "операторам", developer: "разработчикам", admin: "администраторам" } as Record<string, string>)[r] || r;
}

function TaskView({ id, me, onDone }: { id: number; me: Me | null; onDone: () => void }) {
  const [task, setTask] = useState<TaskFull | null>(null);
  const [values, setValues] = useState<Record<string, unknown>>({});
  const [comment, setComment] = useState("");
  const [err, setErr] = useState<string | null>(null);
  const [fileUrl, setFileUrl] = useState<{ url: string; type: string; name: string } | null>(null);
  const load = () =>
    api<TaskFull>(`/api/tasks/${id}`).then((t) => {
      setTask(t);
      setValues({ ...t.data, ...(t.result || {}) });
      setComment(t.comment || "");
      if (t.files.length && !fileUrl) openFile(t.files[0]);
    }).catch((e) => setErr((e as Error).message));
  const openFile = async (f: { id: number; name: string; content_type: string }) => {
    setFileUrl({ url: await fetchBlob(`/api/tasks/${id}/files/${f.id}`), type: f.content_type, name: f.name });
  };
  useEffect(() => {
    load();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [id]);
  if (!task) return <div className="page">{err ? <div className="error-box">{err}</div> : <span className="muted">Загрузка…</span>}</div>;
  const open = task.status === "pending";
  const lockedByOther = !!task.assignee_user && task.assignee_user !== me?.username;
  const decide = async (decision: string) => {
    setErr(null);
    try {
      await api(`/api/tasks/${id}/complete`, { method: "POST", json: { decision, values, comment } });
      onDone();
    } catch (e) {
      setErr((e as Error).message);
    }
  };
  const take = async () => {
    try {
      setTask(await api<TaskFull>(`/api/tasks/${id}/take`, { method: "POST" }));
    } catch (e) {
      setErr((e as Error).message);
    }
  };
  return (
    <div className="page task-page">
      <header className="page-head">
        <div>
          <a className="link" href="#/tasks">← Задачи</a>
          <h1>#{task.id} {task.title}</h1>
          <div className="muted small">
            {task.process_name && <>Процесс «{task.process_name}»{task.job_id && <> · <a href={`#/jobs/${task.job_id}`}>запуск #{task.job_id}</a></>} · </>}
            создана {fmtTime(task.created_at)}{task.due_at && <> · срок {fmtTime(task.due_at)}</>}
          </div>
        </div>
        {open && !task.assignee_user && <button className="secondary" onClick={take}>Взять себе</button>}
      </header>
      {task.description && <p className="lead">{task.description}</p>}
      <div className={task.files.length ? "task-grid" : ""}>
        {task.files.length > 0 && (
          <div className="task-preview card">
            <div className="row small">
              {task.files.map((f) => (
                <button key={f.id} className={`link small ${fileUrl?.name === f.name ? "strong" : ""}`} onClick={() => openFile(f)}>{f.name}</button>
              ))}
            </div>
            {fileUrl && (fileUrl.type.startsWith("image/")
              ? <img src={fileUrl.url} alt={fileUrl.name} />
              : fileUrl.type === "application/pdf"
                ? <iframe title={fileUrl.name} src={fileUrl.url} />
                : <a href={fileUrl.url} download={fileUrl.name}>Скачать {fileUrl.name}</a>)}
          </div>
        )}
        <div className="card task-form">
          {task.form.length === 0 && <p className="muted">Полей нет — выберите решение.</p>}
          {task.form.map((f) => (
            <TaskInput key={f.name} f={f} value={values[f.name]} disabled={!open || lockedByOther}
                       onChange={(v) => setValues({ ...values, [f.name]: v })} />
          ))}
          <label className="field"><span>Комментарий</span>
            <textarea rows={2} value={comment} disabled={!open} onChange={(e) => setComment(e.target.value)} />
          </label>
          {err && <div className="error-box">{err}</div>}
          {open ? (
            lockedByOther ? <div className="info-box">Задачу выполняет {task.assignee_user}</div> : (
              <div className="row end">
                {task.decisions.map((d, i) => (
                  <button key={d} className={i === 0 ? "" : "secondary"} onClick={() => decide(d)}>{d}</button>
                ))}
              </div>
            )
          ) : (
            <div className="info-box">
              {STATUS[task.status]}{task.decision && <>: <b>{task.decision}</b></>}{task.completed_by && <> · {task.completed_by}</>} · {fmtTime(task.completed_at)}
              {task.completed_job_id && <> · <a href={`#/jobs/${task.completed_job_id}`}>запущен процесс #{task.completed_job_id}</a></>}
            </div>
          )}
        </div>
      </div>
    </div>
  );
}

function TaskInput({ f, value, disabled, onChange }: { f: TaskField; value: unknown; disabled: boolean; onChange: (v: unknown) => void }) {
  const label = <span>{f.label}{f.required && <b className="req"> *</b>}</span>;
  const v = value === null || value === undefined ? "" : String(value);
  if (f.type === "boolean")
    return <label className="field checkbox"><input type="checkbox" disabled={disabled} checked={value === true || value === "true"} onChange={(e) => onChange(e.target.checked)} />{label}</label>;
  let input;
  if (f.type === "select")
    input = <select disabled={disabled} value={v} onChange={(e) => onChange(e.target.value)}><option value="" />{(f.options || []).map((o) => <option key={o}>{o}</option>)}</select>;
  else if (f.type === "textarea") input = <textarea rows={3} disabled={disabled} value={v} onChange={(e) => onChange(e.target.value)} />;
  else input = <input disabled={disabled} type={f.type === "date" ? "date" : "text"} inputMode={f.type === "number" ? "decimal" : undefined} value={v} onChange={(e) => onChange(e.target.value)} />;
  return <label className="field">{label}{input}</label>;
}
