import { useEffect, useState } from "react";
import { api, can, fetchBlob, Me } from "../api";
import { navigate } from "../App";

type Step = { app: string; title: string };
type Seq = { steps: Step[]; count: number; users: number; avg_seconds: number; per_day: number; hours_per_month: number; suggest: string[] };
type Ping = { apps: string[]; episodes: number; switches: number; users: number; hours_per_month: number; suggest: string[] };
type Edge = { from: string; to: string; count: number; users: number };
type Analysis = {
  days: number; events: number; observed_days: number; retention_days: number; users_count: number; k: number; hidden_titles: number;
  apps: { app: string; hours: number }[]; sequences: Seq[]; pingpong: Ping[]; transitions: Edge[];
};
type Roi = { saved_hours_per_month: number; fte: number; monthly_savings: number; one_time_cost: number; first_year: number; payback_months: number | null };

const rub = (n: number) => n.toLocaleString("ru-RU") + " ₽";

export default function Discovery({ me }: { me: Me | null }) {
  const [days, setDays] = useState(14);
  const [minCount, setMinCount] = useState(5);
  const [data, setData] = useState<Analysis | null>(null);
  const [err, setErr] = useState<string | null>(null);
  const [form, setForm] = useState({ title: "", hours_per_month: 20, hour_cost: 900, automation_share: 0.8, dev_days: 3, day_cost: 25000, support_hours_per_month: 2, infra_per_month: 0 });
  const [roi, setRoi] = useState<Roi | null>(null);

  const load = () => api<Analysis>(`/api/discovery/analysis?days=${days}&min_count=${minCount}`).then(setData).catch((e) => setErr((e as Error).message));
  useEffect(() => { load(); /* eslint-disable-next-line react-hooks/exhaustive-deps */ }, [days, minCount]);
  useEffect(() => {
    const { title, ...body } = form;
    void title;
    api<Roi>("/api/discovery/roi", { method: "POST", json: body }).then(setRoi).catch(() => setRoi(null));
  }, [form]);

  const pick = (title: string, hours: number) => {
    setForm({ ...form, title, hours_per_month: hours });
    document.getElementById("roi")?.scrollIntoView({ behavior: "smooth" });
  };
  const download = async (fmt: "xes" | "csv") => {
    try {
      const url = await fetchBlob(`/api/discovery/export?fmt=${fmt}&days=${days}`);
      const a = document.createElement("a");
      a.href = url; a.download = `gebrpa-taskmining.${fmt}`; a.click();
      setTimeout(() => URL.revokeObjectURL(url), 5000);
    } catch (e) { setErr((e as Error).message); }
  };
  const toProcess = async (s: Seq) => {
    const name = "Из поиска процессов: " + s.steps.map((x) => x.app.replace(/\.exe$/i, "")).join(" → ");
    try {
      const r = await api<{ id: number }>("/api/discovery/draft", { method: "POST",
        json: { name: name.slice(0, 190), steps: s.steps, hours_per_month: s.hours_per_month, count_per_day: s.per_day, avg_seconds: s.avg_seconds } });
      navigate(`/designer/${r.id}`);
    } catch (e) { setErr((e as Error).message); }
  };
  const num = (k: keyof typeof form, step = 1) => (
    <input type="number" step={step} value={form[k] as number} onChange={(e) => setForm({ ...form, [k]: Number(e.target.value) })} />
  );

  return (
    <div className="page">
      <header className="page-head"><h1>Поиск процессов</h1></header>
      <p className="muted lead">
        Что автоматизировать первым: агент GebRPA Task Mining на рабочих местах фиксирует активную программу и окно,
        обезличивает их на месте (цифры, ФИО, почта, телефоны, коды, имена файлов), а здесь видны повторяющиеся цепочки
        действий, «пинг-понг» между программами и карта переходов — с оценкой часов в месяц. Клавиши, щелчки, экран
        и содержимое документов не собираются; анализируются процессы, а не сотрудники.
      </p>
      <div className="info-box small">
        Агент ставится на АРМ отдельно (Python 3.8+, без сторонних пакетов), показывает сотруднику, что собирается, и спрашивает согласие:{" "}
        <code>python -m gebrpa_taskmining init --server {window.location.origin} --token &lt;RPA_DISCOVERY_TOKEN&gt;</code>, затем{" "}
        <code>python -m gebrpa_taskmining run</code>. Сотрудник видит всё отправленное (<code>show</code>), ставит паузу и удаляет свои данные (<code>forget</code>).
        На сервер уходит псевдоним, а не логин; данные хранятся {data?.retention_days ?? 30} дн. (RPA_DISCOVERY_DAYS);
        окна, которые видели меньше {data?.k ?? 3} сотрудников, скрываются (RPA_DISCOVERY_K). Подробно — docs/task-mining.md.
      </div>
      {err && <div className="error-box">{err}</div>}
      <div className="row">
        <label className="field inline"><span>Период, дней</span><input type="number" min={1} max={90} value={days} onChange={(e) => setDays(Number(e.target.value) || 14)} /></label>
        <label className="field inline"><span>Повторов не меньше</span><input type="number" min={2} value={minCount} onChange={(e) => setMinCount(Number(e.target.value) || 5)} /></label>
        <span className="spacer" />
        {data && <span className="muted small">{data.events} событий · {data.users_count} сотр. · ~{data.observed_days} дн. наблюдения{data.hidden_titles ? ` · скрыто редких окон: ${data.hidden_titles}` : ""}</span>}
        {data && data.events > 0 && <>
          <button className="secondary small" onClick={() => download("xes")} title="IEEE XES — для PM4Py, ProM, Apromore">Журнал XES</button>
          <button className="secondary small" onClick={() => download("csv")}>CSV</button>
        </>}
      </div>

      {data && data.events === 0 && <div className="empty">Данных пока нет — запустите агента на рабочих местах.</div>}

      {data && data.sequences.length > 0 && (
        <section>
          <h3>Повторяющиеся цепочки действий</h3>
          <table className="table">
            <thead><tr><th>Цепочка</th><th>Повторов</th><th>В день</th><th>Длительность</th><th>Часов в месяц</th><th>Чем автоматизировать</th><th /></tr></thead>
            <tbody>
              {data.sequences.map((s, i) => (
                <tr key={i}>
                  <td>
                    <div className="chain">
                      {s.steps.map((st, j) => (
                        <span key={j} className="chain-step" title={st.title}><b>{st.app}</b> {st.title}</span>
                      ))}
                    </div>
                  </td>
                  <td>{s.count}{s.users > 1 ? ` · ${s.users} сотр.` : ""}</td>
                  <td>{s.per_day}</td>
                  <td>{Math.round(s.avg_seconds / 60 * 10) / 10} мин</td>
                  <td><b>{s.hours_per_month}</b></td>
                  <td className="small">{s.suggest.join("; ")}</td>
                  <td className="nowrap">
                    <button className="secondary small" onClick={() => pick(s.steps.map((x) => x.app).join(" → "), s.hours_per_month)}>Экономия</button>{" "}
                    {can(me, "developer") && <button className="small" onClick={() => toProcess(s)} title="Черновик процесса: по шагу на окно, с подсказкой блоков">В процесс</button>}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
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

      {data && data.transitions.length > 0 && (
        <section>
          <h3>Карта переходов</h3>
          <p className="muted small">Что за чем делают чаще всего (directly-follows graph). Полную карту процесса постройте в PM4Py, ProM или Apromore по журналу XES.</p>
          <table className="table compact">
            <thead><tr><th>Откуда</th><th /><th>Куда</th><th>Раз</th><th>Сотр.</th></tr></thead>
            <tbody>
              {data.transitions.map((t, i) => (
                <tr key={i}><td className="small">{t.from}</td><td className="muted">→</td><td className="small">{t.to}</td><td><b>{t.count}</b></td><td>{t.users}</td></tr>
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
            <label className="field"><span>Доля работы, которую заберёт робот</span>{num("automation_share", 0.05)}</label>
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
    </div>
  );
}
