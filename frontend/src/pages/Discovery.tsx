import { useEffect, useState } from "react";
import { api, can, Me } from "../api";

type Step = { app: string; title: string };
type Seq = { steps: Step[]; count: number; users: number; avg_seconds: number; per_day: number; hours_per_month: number; suggest: string[] };
type Ping = { apps: string[]; episodes: number; switches: number; users: number; hours_per_month: number; suggest: string[] };
type Analysis = {
  days: number; events: number; observed_days: number; retention_days: number;
  users: { name: string; hours: number }[]; apps: { app: string; hours: number }[]; sequences: Seq[]; pingpong: Ping[];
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
  const num = (k: keyof typeof form, step = 1) => (
    <input type="number" step={step} value={form[k] as number} onChange={(e) => setForm({ ...form, [k]: Number(e.target.value) })} />
  );

  return (
    <div className="page">
      <header className="page-head"><h1>Поиск процессов</h1></header>
      <p className="muted lead">
        Что автоматизировать первым: агент на рабочих местах фиксирует активное приложение и окно (заголовки маскируются —
        цифры, почта, телефоны, коды), а здесь видны повторяющиеся цепочки действий и «пинг-понг» между программами,
        с оценкой часов в месяц. Клавиши, щелчки и экран не собираются.
      </p>
      <div className="info-box small">
        Запуск агента — только с письменного согласия сотрудника (152-ФЗ, ТК РФ):{" "}
        <code>python -m rpa_robot discover --server {window.location.origin} --token &lt;токен робота&gt; --user &lt;метка&gt; --consent</code>.
        Данные хранятся {data?.retention_days ?? 30} дней (RPA_DISCOVERY_DAYS); в отчётах сотрудники — под псевдонимами.
      </div>
      {err && <div className="error-box">{err}</div>}
      <div className="row">
        <label className="field inline"><span>Период, дней</span><input type="number" min={1} max={90} value={days} onChange={(e) => setDays(Number(e.target.value) || 14)} /></label>
        <label className="field inline"><span>Повторов не меньше</span><input type="number" min={2} value={minCount} onChange={(e) => setMinCount(Number(e.target.value) || 5)} /></label>
        <span className="spacer" />
        {data && <span className="muted small">{data.events} событий · {data.users.length} сотр. · ~{data.observed_days} дн. наблюдения</span>}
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
                  <td><button className="secondary small" onClick={() => pick(s.steps.map((x) => x.app).join(" → "), s.hours_per_month)}>Экономия</button></td>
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
