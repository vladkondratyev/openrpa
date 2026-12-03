import { useEffect, useState } from "react";
import { api, can, Me, ROLE_LABEL, setToken, setUnauthorizedHandler } from "./api";
import { Logo, Wordmark } from "./components";
import Analytics from "./pages/Analytics";
import Audit from "./pages/Audit";
import Designer from "./pages/Designer";
import JobDetail from "./pages/JobDetail";
import Jobs from "./pages/Jobs";
import Models from "./pages/Models";
import Marketplace from "./pages/Marketplace";
import Discovery from "./pages/Discovery";
import OcrTemplates from "./pages/OcrTemplates";
import Privacy from "./pages/Privacy";
import Releases from "./pages/Releases";
import Backup from "./pages/Backup";
import Processes from "./pages/Processes";
import Queues from "./pages/Queues";
import Robots from "./pages/Robots";
import Schedules from "./pages/Schedules";
import Secrets from "./pages/Secrets";
import Tasks from "./pages/Tasks";
import Templates from "./pages/Templates";
import Triggers from "./pages/Triggers";
import Users from "./pages/Users";

function useHash(): string {
  const [hash, setHash] = useState(window.location.hash || "#/processes");
  useEffect(() => {
    const on = () => setHash(window.location.hash || "#/processes");
    window.addEventListener("hashchange", on);
    return () => window.removeEventListener("hashchange", on);
  }, []);
  return hash;
}

export function navigate(path: string) {
  window.location.hash = path;
}

type NavItem = { href: string; label: string; match: string[]; role?: string; badge?: boolean };
const NAV: { title: string; items: NavItem[] }[] = [
  {
    title: "Автоматизация",
    items: [
      { href: "#/tasks", label: "Задачи", match: ["#/tasks"], badge: true },
      { href: "#/processes", label: "Процессы", match: ["#/processes", "#/designer"] },
      { href: "#/templates", label: "Шаблоны", match: ["#/templates"] },
      { href: "#/jobs", label: "Запуски", match: ["#/jobs"] },
      { href: "#/schedules", label: "Расписания", match: ["#/schedules"] },
      { href: "#/triggers", label: "Триггеры", match: ["#/triggers"] },
      { href: "#/queues", label: "Очереди", match: ["#/queues"] },
      { href: "#/releases", label: "Выкладка", match: ["#/releases"] },
    ],
  },
  {
    title: "Эксплуатация",
    items: [
      { href: "#/analytics", label: "Аналитика", match: ["#/analytics"] },
      { href: "#/discovery", label: "Поиск процессов", match: ["#/discovery"], role: "developer" },
      { href: "#/robots", label: "Роботы", match: ["#/robots"] },
    ],
  },
  {
    title: "Настройки",
    items: [
      { href: "#/ocr", label: "OCR-шаблоны", match: ["#/ocr"], role: "developer" },
      { href: "#/models", label: "Модели ИИ", match: ["#/models"], role: "viewer" },
      { href: "#/marketplace", label: "Маркетплейс блоков", match: ["#/marketplace"], role: "viewer" },
      { href: "#/secrets", label: "Секреты", match: ["#/secrets"], role: "developer" },
      { href: "#/users", label: "Пользователи", match: ["#/users"], role: "admin" },
      { href: "#/privacy", label: "Персональные данные", match: ["#/privacy"], role: "admin" },
      { href: "#/backup", label: "Резервная копия", match: ["#/backup"], role: "admin" },
      { href: "#/audit", label: "Аудит", match: ["#/audit"], role: "admin" },
    ],
  },
];

export default function App() {
  const hash = useHash();
  const [needLogin, setNeedLogin] = useState(false);
  const [me, setMe] = useState<Me | null>(null);
  const [reloadKey, setReloadKey] = useState(0);
  const [taskCount, setTaskCount] = useState(0);
  useEffect(() => {
    let alive = true;
    const tick = () => api<{ mine: number }>("/api/tasks/count").then((c) => alive && setTaskCount(c.mine)).catch(() => {});
    tick();
    const t = window.setInterval(tick, 15000);
    return () => { alive = false; window.clearInterval(t); };
  }, [reloadKey]);

  useEffect(() => setUnauthorizedHandler(() => setNeedLogin(true)), []);
  useEffect(() => {
    api<Me>("/api/auth/me").then(setMe).catch(() => {});
  }, [reloadKey]);

  const [path, query] = hash.split("?");
  const parts = path.replace(/^#\//, "").split("/");

  // Возврат после корпоративного входа (OIDC/SAML): одноразовый код → токен сессии
  useEffect(() => {
    if (parts[0] !== "sso" || !parts[1]) return;
    const code = parts[1];
    window.history.replaceState(null, "", "#/processes");
    setToken("");
    api<{ token: string }>("/api/auth/sso/exchange", { method: "POST", json: { code } })
      .then((r) => { setToken(r.token); setNeedLogin(false); setReloadKey((k) => k + 1); window.location.hash = "#/processes"; })
      .catch((e) => { alert((e as Error).message); setNeedLogin(true); });
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [parts[0], parts[1]]);
  const params = new URLSearchParams(query || "");

  let page;
  if (parts[0] === "designer" && parts[1]) {
    page = <Designer key={parts[1]} processId={Number(parts[1])} focusNode={params.get("node")} />;
  } else if (parts[0] === "jobs" && parts[1]) {
    page = <JobDetail key={parts[1]} jobId={Number(parts[1])} me={me} />;
  } else if (parts[0] === "jobs") {
    page = <Jobs processId={params.get("process") ? Number(params.get("process")) : undefined} />;
  } else if (parts[0] === "tasks") {
    page = <Tasks key={parts[1] || "list"} me={me} taskId={parts[1] ? Number(parts[1]) : undefined} />;
  } else if (parts[0] === "triggers") page = <Triggers />;
  else if (parts[0] === "robots") page = <Robots />;
  else if (parts[0] === "schedules") page = <Schedules />;
  else if (parts[0] === "templates") page = <Templates />;
  else if (parts[0] === "queues") page = <Queues queueId={parts[1] ? Number(parts[1]) : undefined} />;
  else if (parts[0] === "analytics") page = <Analytics />;
  else if (parts[0] === "secrets") page = <Secrets />;
  else if (parts[0] === "models") page = <Models me={me} />;
  else if (parts[0] === "ocr") page = <OcrTemplates />;
  else if (parts[0] === "marketplace") page = <Marketplace me={me} />;
  else if (parts[0] === "discovery") page = <Discovery me={me} />;
  else if (parts[0] === "users") page = <Users />;
  else if (parts[0] === "audit") page = <Audit />;
  else if (parts[0] === "privacy") page = <Privacy />;
  else if (parts[0] === "releases") page = <Releases me={me} />;
  else if (parts[0] === "backup") page = <Backup />;
  else page = <Processes />;

  const logout = () => {
    setToken("");
    setMe(null);
    setNeedLogin(true);
  };

  return (
    <div className="app">
      <aside className="sidebar">
        <a className="brand" href="#/processes">
          <Logo size={30} />
          <Wordmark height={17} />
        </a>
        <nav>
          {NAV.map((g) => (
            <div key={g.title} className="nav-group">
              <div className="nav-title">{g.title}</div>
              {g.items
                .filter((n) => !n.role || !me || can(me, n.role))
                .map((n) => (
                  <a key={n.href} href={n.href} className={n.match.some((m) => path.startsWith(m)) ? "active" : ""}>
                    {n.label}
                    {n.badge && taskCount > 0 && <span className="nav-badge">{taskCount}</span>}
                  </a>
                ))}
            </div>
          ))}
        </nav>
        <div className="me">
          {me && (
            <div className="small">
              <div className="strong">{me.username}</div>
              <div className="muted-dark">{ROLE_LABEL[me.role] || me.role}</div>
            </div>
          )}
          <button className="link small" onClick={logout}>
            {me ? "Выйти" : "Войти"}
          </button>
        </div>
      </aside>
      <main className="main" key={reloadKey}>
        {page}
      </main>
      {needLogin && (
        <LoginDialog
          onDone={() => {
            setNeedLogin(false);
            setReloadKey((k) => k + 1);
          }}
          onCancel={() => setNeedLogin(false)}
        />
      )}
    </div>
  );
}

function LoginDialog({ onDone, onCancel }: { onDone: () => void; onCancel: () => void }) {
  const [mode, setMode] = useState<"password" | "token">("password");
  const [username, setUsername] = useState("");
  const [password, setPassword] = useState("");
  const [token, setTokenInput] = useState("");
  const [error, setError] = useState<string | null>(null);
  const [sso, setSso] = useState<{ kind: string; name: string; url: string }[]>([]);
  useEffect(() => {
    api<{ providers: { kind: string; name: string; url: string }[] }>("/api/auth/sso").then((r) => setSso(r.providers)).catch(() => {});
  }, []);

  const submit = async (e: React.FormEvent) => {
    e.preventDefault();
    setError(null);
    if (mode === "token") {
      setToken(token.trim());
      onDone();
      return;
    }
    try {
      setToken("");
      const r = await api<{ token: string }>("/api/auth/login", { method: "POST", json: { username, password } });
      setToken(r.token);
      onDone();
    } catch (err) {
      setError((err as Error).message);
    }
  };

  return (
    <div className="modal-backdrop login-backdrop">
      <form className="modal login" onSubmit={submit}>
        <div className="login-logo">
          <Logo size={64} />
          <div className="login-wordmark"><Wordmark height={24} light /></div>
        </div>
        {sso.length > 0 && (
          <div className="sso-buttons">
            {sso.map((p) => (
              <a key={p.kind} className="button sso" href={p.url}>🔐 {p.name}</a>
            ))}
            <div className="or muted small">или</div>
          </div>
        )}
        <div className="tabs-inline">
          <button type="button" className={mode === "password" ? "on" : ""} onClick={() => setMode("password")}>
            Логин и пароль
          </button>
          <button type="button" className={mode === "token" ? "on" : ""} onClick={() => setMode("token")}>
            Токен
          </button>
        </div>
        {mode === "password" ? (
          <>
            <label className="field">
              <span>Логин</span>
              <input autoFocus autoComplete="username" value={username} onChange={(e) => setUsername(e.target.value)} />
            </label>
            <label className="field">
              <span>Пароль</span>
              <input type="password" autoComplete="current-password" value={password} onChange={(e) => setPassword(e.target.value)} />
            </label>
            <p className="muted small">Доменная учётная запись работает, если оркестратор подключён к LDAP / Active Directory.</p>
          </>
        ) : (
          <label className="field">
            <span>Токен доступа</span>
            <input autoFocus type="password" value={token} onChange={(e) => setTokenInput(e.target.value)} />
            <small className="muted">RPA_TOKEN оркестратора или персональный API-токен.</small>
          </label>
        )}
        {error && <div className="error-box">{error}</div>}
        <div className="row end">
          <button type="button" className="secondary" onClick={onCancel}>
            Отмена
          </button>
          <button type="submit">Войти</button>
        </div>
      </form>
    </div>
  );
}
