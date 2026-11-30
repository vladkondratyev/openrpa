import { useEffect, useState } from "react";
import { api, can, fmtTime, Me } from "../api";
import { DiffView, ProcessDiff } from "../components";

type Rel = { id: number; process_id: number; process_name: string; env: string; version: number; previous: number | null;
  status: string; comment: string; requested_by: string; decided_by: string | null; decision_comment: string;
  created_at: string; decided_at: string | null; diff?: ProcessDiff; diff_from?: number | null };

const STATUS: Record<string, string> = { pending: "ждёт подтверждения", approved: "выложено", rejected: "отклонено", cancelled: "отменено" };

export default function Releases({ me }: { me: Me | null }) {
  const [all, setAll] = useState(false);
  const [list, setList] = useState<Rel[]>([]);
  const [open, setOpen] = useState<Rel | null>(null);
  const [err, setErr] = useState<string | null>(null);
  const load = () => api<Rel[]>(`/api/releases?status=${all ? "all" : "pending"}`).then(setList).catch((e) => setErr((e as Error).message));
  useEffect(() => { load(); /* eslint-disable-next-line react-hooks/exhaustive-deps */ }, [all]);
  const show = async (r: Rel) => setOpen(await api<Rel>(`/api/releases/${r.id}`));
  const decide = async (r: Rel, action: "approve" | "reject") => {
    const comment = prompt(action === "approve" ? "Комментарий (необязательно):" : "Почему отклоняете?", "") ;
    if (comment === null) return;
    try { await api(`/api/releases/${r.id}/${action}`, { method: "POST", json: { comment } }); setOpen(null); load(); }
    catch (e) { setErr((e as Error).message); }
  };
  const mine = (r: Rel) => me?.username === r.requested_by;
  return (
    <div className="page">
      <header className="page-head"><h1>Выкладка</h1><span className="spacer" />
        <label className="small"><input type="checkbox" checked={all} onChange={(e) => setAll(e.target.checked)} /> вся история</label></header>
      <p className="muted lead">Заявки на выкладку версий процессов в тест и прод. Выкладку в прод подтверждает другой разработчик — не автор заявки (правило «четырёх глаз»). Перед решением посмотрите, что изменилось.</p>
      {err && <div className="error-box" onClick={() => setErr(null)}>{err}</div>}
      {list.length === 0 && <div className="empty">{all ? "Выкладок ещё не было." : "Заявок, ждущих подтверждения, нет."}</div>}
      {list.length > 0 && (
        <table className="table">
          <thead><tr><th>Процесс</th><th>Куда</th><th>Версия</th><th>Автор</th><th>Комментарий</th><th>Статус</th><th /></tr></thead>
          <tbody>
            {list.map((r) => (
              <tr key={r.id}>
                <td><a href={`#/designer/${r.process_id}`}>{r.process_name}</a></td>
                <td><span className={`env-badge env-${r.env}`}>{r.env === "prod" ? "прод" : "тест"}</span></td>
                <td>v{r.version}</td>
                <td className="small">{r.requested_by}<div className="muted">{fmtTime(r.created_at)}</div></td>
                <td className="small">{r.comment || "—"}</td>
                <td className="small">{STATUS[r.status]}{r.decided_by && <div className="muted">{r.decided_by}{r.decision_comment ? `: ${r.decision_comment}` : ""}</div>}</td>
                <td className="nowrap"><button className="secondary small" onClick={() => show(r)}>Что изменилось</button></td>
              </tr>
            ))}
          </tbody>
        </table>
      )}
      {open && (
        <div className="modal-backdrop" onClick={() => setOpen(null)}>
          <div className="modal wide" onClick={(e) => e.stopPropagation()}>
            <h3>{open.process_name}: v{open.version} → {open.env === "prod" ? "прод" : "тест"}</h3>
            <p className="muted small">{open.diff_from ? `Сравнение с версией, которая сейчас в окружении (v${open.diff_from}).` : "В окружении ещё ничего нет — показан весь процесс."} Заявку создал {open.requested_by}{open.comment ? `: «${open.comment}»` : ""}.</p>
            {open.diff && <DiffView d={open.diff} />}
            <div className="row end">
              <button className="secondary" onClick={() => setOpen(null)}>Закрыть</button>
              {open.status === "pending" && can(me, "developer") && (mine(open)
                ? <span className="muted small">Вашу заявку подтверждает другой разработчик</span>
                : <><button className="danger" onClick={() => decide(open, "reject")}>Отклонить</button>
                   <button onClick={() => decide(open, "approve")}>Подтвердить выкладку</button></>)}
            </div>
          </div>
        </div>
      )}
    </div>
  );
}
