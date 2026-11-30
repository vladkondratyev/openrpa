import { useEffect, useMemo, useState } from "react";
import { Background, Controls, Edge, MarkerType, Node, Position, ReactFlow } from "@xyflow/react";
import { api, can, fetchBlob, Me } from "../api";
import { navigate } from "../App";

type Step = { app: string; title: string; role?: string; name?: string };
type Auto = { score: number; level: string; reasons: string[] };
type Seq = { steps: Step[]; count: number; users: number; avg_seconds: number; per_day: number; hours_per_month: number;
  automatability: Auto; value: number; suggest: string[] };
type Ping = { apps: string[]; episodes: number; switches: number; users: number; hours_per_month: number; suggest: string[] };
type MapNode = { id: string; label: string; app: string; count: number; level: number };
type MapEdge = { from: string; to: string; count: number; users: number };
type Analysis = {
  days: number; events: number; actions: number; observed_days: number; retention_days: number; users_count: number; k: number;
  hidden_titles: number; apps: { app: string; hours: number }[]; sequences: Seq[]; pingpong: Ping[];
  map: { nodes: MapNode[]; edges: MapEdge[] };
};
type Variant = { steps: string[]; count: number; share: number; avg_seconds: number; extra: string[]; missing: string[]; main: boolean };
type Variants = { instances: number; variants: number; avg_seconds: number; rows: Variant[] };
type Impact = { process_id: number; process: string; created_at: string; first_run: string | null; runs: number;
  before_hours: number; after_hours: number | null; robot_hours: number; change: number | null; drift?: boolean };
type Roi = { saved_hours_per_month: number; fte: number; monthly_savings: number; one_time_cost: number; first_year: number; payback_months: number | null };

const rub = (n: number) => n.toLocaleString("ru-RU") + " ₽";
const ROLE: Record<string, string> = { button: "кнопка", edit: "поле", menuitem: "пункт меню", tab: "вкладка", checkbox: "флажок",
  radio: "переключатель", combobox: "список", link: "ссылка", listitem: "строка", cell: "ячейка", text: "текст", list: "таблица", other: "элемент" };
const stepText = (s: Step) => (s.role ? `${ROLE[s.role] || s.role}${s.name ? ` «${s.name}»` : ""}` : s.title);
const mins = (sec: number) => `${Math.round((sec / 60) * 10) / 10} мин`;
const PALETTE = ["#4f46e5", "#0d9488", "#b45309", "#9333ea", "#0369a1", "#be123c", "#15803d", "#a16207"];

function ProcessMap(props: { nodes: MapNode[]; edges: MapEdge[] }) {
  const { rfNodes, rfEdges } = useMemo(() => {
    let { nodes, edges } = props;
    const apps = Array.from(new Set(nodes.map((n) => n.app)));
    const perLevel: Record<number, number> = {};
    const maxEdge = Math.max(1, ...edges.map((e) => e.count));
    edges = edges.filter((e) => e.count >= maxEdge * 0.08);  // редкие переходы — шум
    const used = new Set(edges.flatMap((e) => [e.from, e.to]));
    nodes = nodes.filter((n) => used.has(n.id));
    const rfNodes: Node[] = nodes.map((n) => {
      const row = (perLevel[n.level] = (perLevel[n.level] ?? -1) + 1);
      const color = PALETTE[apps.indexOf(n.app) % PALETTE.length];
      return { id: n.id, position: { x: n.level * 290, y: row * 120 }, draggable: true,
        sourcePosition: Position.Right, targetPosition: Position.Left,
        data: { label: <div title={n.label}><b style={{ color }}>{n.app}</b><div className="small">{n.label.split(" · ").slice(1).join(" · ") || "—"}</div><div className="muted small">{n.count} раз</div></div> },
        style: { width: 230, fontSize: 12, borderColor: color, borderWidth: 2, textAlign: "left" } };
    });
    const rfEdges: Edge[] = edges.map((e, i) => ({ id: `e${i}`, source: e.from, target: e.to, label: String(e.count),
      markerEnd: { type: MarkerType.ArrowClosed }, style: { strokeWidth: 1 + (5 * e.count) / maxEdge, stroke: "#6366f1" },
      labelStyle: { fontSize: 11, fontWeight: 700 } }));
    return { rfNodes, rfEdges };
  }, [props]);
  return (
    <div className="pmap">
      <ReactFlow nodes={rfNodes} edges={rfEdges} fitView fitViewOptions={{ padding: 0.08 }} nodesConnectable={false} proOptions={{ hideAttribution: true }}>
        <Background /><Controls showInteractive={false} />
      </ReactFlow>
    </div>
  );
}

export default function Discovery({ me }: { me: Me | null }) {
  const [days, setDays] = useState(14);
  const [minCount, setMinCount] = useState(5);
  const [data, setData] = useState<Analysis | null>(null);
  const [impact, setImpact] = useState<Impact[]>([]);
  const [err, setErr] = useState<string | null>(null);
  const [busy, setBusy] = useState<string | null>(null);
  const [vars, setVars] = useState<{ seq: Seq; v: Variants | null } | null>(null);
  const [form, setForm] = useState({ title: "", hours_per_month: 20, hour_cost: 900, automation_share: 0.8, dev_days: 3, day_cost: 25000, support_hours_per_month: 2, infra_per_month: 0 });
  const [roi, setRoi] = useState<Roi | null>(null);
  const dev = can(me, "developer");

  const load = () => api<Analysis>(`/api/discovery/analysis?days=${days}&min_count=${minCount}`).then(setData).catch((e) => setErr((e as Error).message));
  useEffect(() => { load(); /* eslint-disable-next-line react-hooks/exhaustive-deps */ }, [days, minCount]);
  useEffect(() => { if (dev) api<Impact[]>("/api/discovery/impact").then(setImpact).catch(() => {}); }, [dev]);
  useEffect(() => {
    const { title, ...body } = form;
    void title;
    api<Roi>("/api/discovery/roi", { method: "POST", json: body }).then(setRoi).catch(() => setRoi(null));
  }, [form]);

  const pick = (title: string, hours: number, share = 0.8) => {
    setForm({ ...form, title, hours_per_month: hours, automation_share: Math.round(share * 100) / 100 });
    document.getElementById("roi")?.scrollIntoView({ behavior: "smooth" });
  };
  const num = (k: keyof typeof form, step = 1) => (
    <input type="number" step={step} value={form[k] as number} onChange={(e) => setForm({ ...form, [k]: Number(e.target.value) })} />
  );
  const download = async (fmt: "xes" | "csv") => {
    try {
      const url = await fetchBlob(`/api/discovery/export?fmt=${fmt}&days=${days}`);
      const a = document.createElement("a");
      a.href = url; a.download = `gebrpa-taskmining.${fmt}`; a.click();
      setTimeout(() => URL.revokeObjectURL(url), 5000);
    } catch (e) { setErr((e as Error).message); }
  };
  const toProcess = async (s: Seq, ai: boolean) => {
    const name = "Из поиска процессов: " + Array.from(new Set(s.steps.map((x) => x.app.replace(/\.exe$/i, "")))).join(" → ");
    setBusy((ai ? "ai:" : "bl:") + s.steps.length + s.count);
    try {
      const r = await api<{ id: number }>("/api/discovery/draft", { method: "POST",
        json: { name: name.slice(0, 190), steps: s.steps, hours_per_month: s.hours_per_month, count_per_day: s.per_day, avg_seconds: s.avg_seconds, ai } });
      navigate(`/designer/${r.id}`);
    } catch (e) { setErr((e as Error).message); } finally { setBusy(null); }
  };
  const showVariants = async (s: Seq) => {
    setVars({ seq: s, v: null });
    try { setVars({ seq: s, v: await api<Variants>("/api/discovery/variants", { method: "POST", json: { steps: s.steps, days } }) }); }
    catch (e) { setErr((e as Error).message); setVars(null); }
  };

  return (
    <div className="page">
      <header className="page-head"><h1>Поиск процессов</h1></header>
      <p className="muted lead">
        Что автоматизировать первым: агент GebRPA Task Mining на рабочих местах фиксирует активную программу и окно,
        а в режиме действий — тип и подпись элемента, по которому щёлкнули («кнопка „Провести“»). Всё обезличивается на месте;
        значения полей, клавиши и экран не собираются. Здесь — карта процесса, повторяющиеся цепочки с оценкой
        автоматизируемости и черновик робота в один щелчок. Анализируются процессы, а не сотрудники.
      </p>
      <div className="info-box small">
        Агент ставится на АРМ отдельно (Python 3.8+, без сторонних пакетов), показывает сотруднику, что собирается, и спрашивает согласие:{" "}
        <code>python -m gebrpa_taskmining init --server {window.location.origin} --token &lt;RPA_DISCOVERY_TOKEN&gt; [--actions]</code>, затем{" "}
        <code>python -m gebrpa_taskmining run --window</code>. Массовая установка — политика организации (<code>policy.json</code>, скрипт для GPO).
        Данные хранятся {data?.retention_days ?? 30} дн.; окна и подписи, которые видели меньше {data?.k ?? 3} сотрудников, скрываются. Подробно — docs/task-mining.md.
      </div>
      {err && <div className="error-box" onClick={() => setErr(null)}>{err}</div>}
      <div className="row">
        <label className="field inline"><span>Период, дней</span><input type="number" min={1} max={90} value={days} onChange={(e) => setDays(Number(e.target.value) || 14)} /></label>
        <label className="field inline"><span>Повторов не меньше</span><input type="number" min={2} value={minCount} onChange={(e) => setMinCount(Number(e.target.value) || 5)} /></label>
        <span className="spacer" />
        {data && <span className="muted small">{data.events} событий{data.actions ? ` (щелчков: ${data.actions})` : ""} · {data.users_count} сотр. · ~{data.observed_days} дн.{data.hidden_titles ? ` · скрыто редких: ${data.hidden_titles}` : ""}</span>}
        {data && data.events > 0 && <>
          <button className="secondary small" onClick={() => download("xes")} title="IEEE XES — для PM4Py, ProM, Apromore">Журнал XES</button>
          <button className="secondary small" onClick={() => download("csv")}>CSV</button>
        </>}
      </div>

      {data && data.events === 0 && <div className="empty">Данных пока нет — запустите агента на рабочих местах.</div>}

      {data && data.sequences.length > 0 && (
        <section>
          <h3>Кандидаты на автоматизацию</h3>
          <p className="muted small">Сортировка по ценности: часы ручной работы × автоматизируемость (есть ли готовые блоки и API для этих программ).</p>
          <table className="table">
            <thead><tr><th>Цепочка</th><th>Повторов</th><th>В день</th><th>Длит.</th><th>Ч/мес</th><th>Автоматизируемость</th><th>Ценность, ч/мес</th><th /></tr></thead>
            <tbody>
              {data.sequences.map((s, i) => (
                <tr key={i}>
                  <td>
                    <div className="chain">
                      {s.steps.map((st, j) => (
                        <span key={j} className={"chain-step" + (st.role ? " act" : "")} title={`${st.app} · ${st.title}`}><b>{st.app}</b> {stepText(st)}</span>
                      ))}
                    </div>
                  </td>
                  <td>{s.count}{s.users > 1 ? ` · ${s.users} сотр.` : ""}</td>
                  <td>{s.per_day}</td>
                  <td>{mins(s.avg_seconds)}</td>
                  <td>{s.hours_per_month}</td>
                  <td><span className={`auto auto-${s.automatability.score >= 80 ? "hi" : s.automatability.score >= 60 ? "mid" : "lo"}`}
                            title={s.automatability.reasons.join("\n") + "\n\nБлоки: " + s.suggest.join("; ")}>{s.automatability.score}% · {s.automatability.level}</span></td>
                  <td><b>{s.value}</b></td>
                  <td className="nowrap">
                    <button className="secondary small" onClick={() => showVariants(s)} title="Как на самом деле выполняют эту цепочку">Варианты</button>{" "}
                    <button className="secondary small" onClick={() => pick(s.steps.map((x) => x.app).join(" → "), s.hours_per_month, s.automatability.score / 100)}>Экономия</button>{" "}
                    {dev && <>
                      <button className="small" disabled={!!busy} onClick={() => toProcess(s, false)} title="Черновик из настоящих блоков: браузер, Excel, почта, окна программ">В процесс</button>{" "}
                      <button className="small secondary" disabled={!!busy} onClick={() => toProcess(s, true)} title="Схему соберёт модель ИИ («Процесс по описанию»)">{busy?.startsWith("ai:") ? "ИИ думает…" : "С ИИ"}</button>
                    </>}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </section>
      )}

      {data && data.map.edges.length > 0 && (
        <section>
          <h3>Карта процесса</h3>
          <p className="muted small">Что за чем делают чаще всего (directly-follows graph): толщина стрелки — частота перехода. Узлы можно перетаскивать; полную карту постройте в PM4Py или ProM по журналу XES.</p>
          <ProcessMap nodes={data.map.nodes} edges={data.map.edges} />
        </section>
      )}

      {data && data.pingpong.length > 0 && (
        <section>
          <h3>«Пинг-понг» между программами — копирование вручную</h3>
          <table className="table">
            <thead><tr><th>Программы</th><th>Эпизодов</th><th>Переключений</th><th>Часов в месяц</th><th>Чем автоматизировать</th><th /></tr></thead>
            <tbody>
              {data.pingpong.map((p, i) => (
                <tr key={i}>
                  <td><b>{p.apps[0]}</b> ⇄ <b>{p.apps[1]}</b></td>
                  <td>{p.episodes}</td><td>{p.switches}</td><td><b>{p.hours_per_month}</b></td>
                  <td className="small">{p.suggest.join("; ")}</td>
                  <td><button className="secondary small" onClick={() => pick(`${p.apps[0]} ⇄ ${p.apps[1]}`, p.hours_per_month)}>Экономия</button></td>
                </tr>
              ))}
            </tbody>
          </table>
        </section>
      )}

      {impact.length > 0 && (
        <section>
          <h3>Эффект: до и после робота</h3>
          <p className="muted small">Процессы, созданные из найденных цепочек. «Было» — ручная работа на момент создания; «стало» — та же цепочка после первого успешного запуска робота.</p>
          <table className="table compact">
            <thead><tr><th>Процесс</th><th>Создан</th><th>Запусков</th><th>Было, ч/мес</th><th>Стало, ч/мес</th><th>Изменение</th><th>Сделал робот, ч</th></tr></thead>
            <tbody>
              {impact.map((x) => (
                <tr key={x.process_id}>
                  <td><a href={`#/designer/${x.process_id}`}>{x.process}</a></td>
                  <td className="small">{new Date(x.created_at).toLocaleDateString("ru-RU")}</td>
                  <td>{x.runs}</td><td>{x.before_hours}</td>
                  <td>{x.after_hours ?? <span className="muted small">{x.runs ? "мало данных" : "ждём запусков"}</span>}</td>
                  <td>{x.change !== null ? <b className={x.change <= 0 ? "pos" : "neg"}>{x.change > 0 ? "+" : ""}{x.change}%</b> : "—"}
                    {x.drift && <div className="sla-risk small" title="Робот работает, но сотрудники по-прежнему делают эту цепочку руками: проверьте, все ли случаи робот покрывает">⚠ ручная работа вернулась</div>}</td>
                  <td>{x.robot_hours}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </section>
      )}

      {data && data.apps.length > 0 && (
        <section>
          <h3>Время по приложениям</h3>
          <div className="bars">
            {data.apps.map((a) => (
              <div key={a.app} className="bar-row">
                <span className="code small">{a.app}</span>
                <span className="bar-track"><span className="bar-fill" style={{ width: `${(a.hours / data.apps[0].hours) * 100}%` }} /></span>
                <span className="small">{a.hours} ч</span>
              </div>
            ))}
          </div>
        </section>
      )}

      <section id="roi">
        <h3>Калькулятор экономии{form.title ? `: ${form.title}` : ""}</h3>
        <div className="roi">
          <div className="roi-form">
            <label className="field"><span>Часов ручной работы в месяц</span>{num("hours_per_month", 0.5)}</label>
            <label className="field"><span>Стоимость часа сотрудника с налогами, ₽</span>{num("hour_cost", 50)}</label>
            <label className="field"><span>Доля работы, которую заберёт робот (по умолчанию — автоматизируемость)</span>{num("automation_share", 0.05)}</label>
            <label className="field"><span>Разработка и внедрение, дней</span>{num("dev_days", 0.5)}</label>
            <label className="field"><span>Стоимость дня разработчика, ₽</span>{num("day_cost", 1000)}</label>
            <label className="field"><span>Сопровождение, часов в месяц</span>{num("support_hours_per_month", 0.5)}</label>
            <label className="field"><span>Машина робота, ₽ в месяц (лицензий у GebRPA нет)</span>{num("infra_per_month", 500)}</label>
          </div>
          {roi && (
            <div className="roi-result">
              <div><span className="muted small">Освободится</span><b>{roi.saved_hours_per_month} ч/мес</b><span className="muted small">≈ {roi.fte} FTE</span></div>
              <div><span className="muted small">Экономия в месяц</span><b>{rub(roi.monthly_savings)}</b></div>
              <div><span className="muted small">Разовые затраты</span><b>{rub(roi.one_time_cost)}</b></div>
              <div><span className="muted small">Окупаемость</span><b>{roi.payback_months !== null ? `${roi.payback_months} мес.` : "не окупается"}</b></div>
              <div><span className="muted small">Итог первого года</span><b className={roi.first_year >= 0 ? "pos" : "neg"}>{rub(roi.first_year)}</b></div>
            </div>
          )}
        </div>
        {!can(me, "admin") && <p className="muted small">Удалить данные сотрудника по его запросу может администратор.</p>}
      </section>

      {vars && (
        <div className="modal-backdrop" onClick={() => setVars(null)}>
          <div className="modal wide" onClick={(e) => e.stopPropagation()}>
            <h3>Варианты выполнения</h3>
            {!vars.v ? <p className="muted">Считаю…</p> : <>
              <p className="muted small">
                Экземпляров: {vars.v.instances} · вариантов: {vars.v.variants} · в среднем {mins(vars.v.avg_seconds)}.
                Лишние шаги — кандидаты на упрощение до автоматизации; редкие варианты — исключения, которые робот должен отдавать человеку.
              </p>
              <table className="table compact">
                <thead><tr><th>Путь</th><th>Доля</th><th>Время</th><th>Отличия</th></tr></thead>
                <tbody>
                  {vars.v.rows.map((r, i) => (
                    <tr key={i}>
                      <td><div className="chain">{r.steps.map((s, j) => <span key={j} className={"chain-step" + (r.extra.includes(s) ? " extra" : "")}>{s}</span>)}</div></td>
                      <td><b>{r.share}%</b><div className="muted small">{r.count} раз</div></td>
                      <td>{mins(r.avg_seconds)}</td>
                      <td className="small">{r.main ? <span className="pos">основной путь</span> : <>
                        {r.extra.length > 0 && <div>+ {r.extra.join(", ")}</div>}
                        {r.missing.length > 0 && <div className="muted">− {r.missing.join(", ")}</div>}
                      </>}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </>}
            <div className="row end"><button className="secondary" onClick={() => setVars(null)}>Закрыть</button></div>
          </div>
        </div>
      )}
    </div>
  );
}
