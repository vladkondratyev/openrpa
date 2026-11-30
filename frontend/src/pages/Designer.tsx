import {
  Background,
  Connection,
  Controls,
  Edge,
  Handle,
  MiniMap,
  Node,
  NodeProps,
  Position,
  ReactFlow,
  ReactFlowProvider,
  useEdgesState,
  useNodesState,
  useReactFlow,
} from "@xyflow/react";
import { createContext, useCallback, useContext, useEffect, useMemo, useRef, useState } from "react";
import { api, BlockDef, Definition, fetchBlob, fmtTime, ParamDef, Process } from "../api";
import { navigate } from "../App";
import { DiffView, parseValue, ProcessDiff, RunDialog, showValue } from "../components";
import { DebugPanel, DebugState, TestCase, TestsSection } from "./DebugPanel";

type Mock = { output?: string; vars?: Record<string, unknown>; error?: string };
type BlockData = {
  blockType: string; params: Record<string, unknown>; label?: string; invalid?: boolean; mock?: Mock;
  breakpoint?: boolean; dbg?: "current" | "visited" | "failed";
};
type SelectorFix = { id: number; node_id: string; old: string; new: string; reason: string; hits: number; created_at: string };
type BlockNode = Node<BlockData, "block">;

const CatalogCtx = createContext<Record<string, BlockDef>>({});

const CATEGORY_COLORS: Record<string, string> = {
  Логика: "#6366f1",
  Web: "#0ea5e9",
  Excel: "#16a34a",
  Файлы: "#d97706",
  Desktop: "#7c3aed",
  "Vision · Citrix": "#db2777",
  "OCR · Документы": "#0d9488",
  ИИ: "#9333ea",
  Банк: "#b45309",
  Данные: "#475569",
  Интеграции: "#2563eb",
  Почта: "#0891b2",
  Уведомления: "#ca8a04",
  Очереди: "#e11d48",
  Документы: "#059669",
  Яндекс: "#dc2626",
  "Яндекс · Хранилища": "#ea580c",
};

let idCounter = 0;
const newId = () => `n${Date.now().toString(36)}${(idCounter++).toString(36)}`;

function edgeStyle(handle?: string | null) {
  return handle === "error"
    ? { style: { stroke: "#dc2626", strokeDasharray: "5 4" }, animated: false }
    : { style: { stroke: "#64748b" } };
}

/** Короткое описание блока на холсте: значение первого обязательного параметра. */
function summary(def: BlockDef | undefined, params: Record<string, unknown>): string {
  if (!def) return "";
  const p = def.params.find((x) => x.required && x.kind !== "code") || def.params[0];
  if (!p) return "";
  const v = params[p.name] ?? p.default;
  const s = showValue(v);
  return s ? `${p.label}: ${s.length > 38 ? s.slice(0, 38) + "…" : s}` : "";
}

function BlockNodeView({ data, selected }: NodeProps<BlockNode>) {
  const catalog = useContext(CatalogCtx);
  const def = catalog[data.blockType];
  const color = CATEGORY_COLORS[def?.category || ""] || "#64748b";
  const outputs = def?.outputs || [];
  const isStart = data.blockType === "core.start";
  return (
    <div className={`block-node ${selected ? "selected" : ""} ${data.invalid ? "invalid" : ""} ${data.dbg ? "dbg-" + data.dbg : ""}`}>
      {!isStart && <Handle type="target" position={Position.Left} id="in" />}
      <div className="block-head" style={{ background: color }}>
        {data.breakpoint && <span className="bp-dot" title="Точка останова" />}
        {def?.title || data.blockType}
        {data.mock && <span className="mock-chip" title="Своя заглушка для пробного запуска">заглушка</span>}
      </div>
      <div className="block-body">
        {data.label && <div className="block-label">{data.label}</div>}
        <div className="block-summary">{summary(def, data.params)}</div>
      </div>
      {outputs.map((o, i) => (
        <div key={o.name}>
          {o.label && (
            <span className="handle-label" style={{ top: `${((i + 1) * 100) / (outputs.length + 1)}%` }}>
              {o.label}
            </span>
          )}
          <Handle
            type="source"
            position={Position.Right}
            id={o.name}
            style={{ top: `${((i + 1) * 100) / (outputs.length + 1)}%` }}
          />
        </div>
      ))}
      {def?.error_output && (
        <Handle type="source" position={Position.Bottom} id="error" className="error-handle" title="Ошибка" />
      )}
    </div>
  );
}

const nodeTypes = { block: BlockNodeView };

function toFlow(def: Definition): { nodes: BlockNode[]; edges: Edge[] } {
  return {
    nodes: def.nodes.map((n, i) => ({
      id: n.id,
      type: "block",
      position: n.position || { x: 80 + i * 260, y: 160 },
      data: { blockType: n.type, params: n.params || {}, label: n.label, ...(n.mock ? { mock: n.mock } : {}) },
    })),
    edges: def.edges.map((e) => ({
      id: e.id || `e-${e.source}-${e.sourceHandle || "out"}`,
      source: e.source,
      sourceHandle: e.sourceHandle || "out",
      target: e.target,
      targetHandle: "in",
      ...edgeStyle(e.sourceHandle),
    })),
  };
}

function fromFlow(nodes: BlockNode[], edges: Edge[], base: Definition): Definition {
  return {
    variables: base.variables,
    outputs: base.outputs,
    ...(base.settings && Object.keys(base.settings).length ? { settings: base.settings } : {}),
    ...(base.tests && base.tests.length ? { tests: base.tests } : {}),
    nodes: nodes.map((n) => ({
      id: n.id,
      type: n.data.blockType,
      ...(n.data.label ? { label: n.data.label } : {}),
      ...(n.data.mock ? { mock: n.data.mock } : {}),
      params: n.data.params,
      position: { x: Math.round(n.position.x), y: Math.round(n.position.y) },
    })),
    edges: edges.map((e) => ({ id: e.id, source: e.source, sourceHandle: e.sourceHandle || "out", target: e.target })),
  };
}

export default function Designer(props: { processId: number; focusNode: string | null }) {
  return (
    <ReactFlowProvider>
      <DesignerInner {...props} />
    </ReactFlowProvider>
  );
}

function DesignerInner({ processId, focusNode }: { processId: number; focusNode: string | null }) {
  const [catalog, setCatalog] = useState<BlockDef[]>([]);
  const [proc, setProc] = useState<Process | null>(null);
  const [meta, setMeta] = useState<Definition>({ variables: [], outputs: [], nodes: [], edges: [] });
  const [nodes, setNodes, onNodesChange] = useNodesState<BlockNode>([]);
  const [edges, setEdges, onEdgesChange] = useEdgesState<Edge>([]);
  const [dirty, setDirty] = useState(false);
  const [status, setStatus] = useState<string | null>(null);
  const [errors, setErrors] = useState<string[]>([]);
  const [running, setRunning] = useState(false);
  const [loadError, setLoadError] = useState<string | null>(null);
  const [secretNames, setSecretNames] = useState<string[]>([]);
  const [debugOpen, setDebugOpen] = useState(false);
  const [debugState, setDebugState] = useState<DebugState | null>(null);
  const [fixes, setFixes] = useState<SelectorFix[]>([]);
  const [fixesOpen, setFixesOpen] = useState(false);
  const [assistOpen, setAssistOpen] = useState(false);
  const loadFixes = () => api<SelectorFix[]>(`/api/selector-fixes?process_id=${processId}`).then(setFixes).catch(() => {});
  useEffect(() => {
    loadFixes();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [processId]);
  useEffect(() => {
    api<{ name: string }[]>("/api/secrets").then((l) => setSecretNames(l.map((x) => x.name))).catch(() => {});
  }, []);
  const flow = useReactFlow();
  const wrapper = useRef<HTMLDivElement>(null);
  const clipboard = useRef<{ nodes: BlockNode[]; edges: Edge[] } | null>(null);

  const byType = useMemo(() => Object.fromEntries(catalog.map((b) => [b.type, b])), [catalog]);

  useEffect(() => {
    Promise.all([api<BlockDef[]>("/api/blocks"), api<Process>(`/api/processes/${processId}`)])
      .then(([blocks, p]) => {
        setCatalog(blocks);
        setProc(p);
        const def = p.definition!;
        setMeta({ ...def, variables: def.variables || [], outputs: def.outputs || [] });
        const f = toFlow(def);
        if (focusNode) f.nodes = f.nodes.map((n) => ({ ...n, selected: n.id === focusNode }));
        setNodes(f.nodes);
        setEdges(f.edges);
        setTimeout(() => {
          const target = focusNode && f.nodes.find((n) => n.id === focusNode);
          if (target) flow.setCenter(target.position.x + 110, target.position.y + 40, { zoom: 1.2 });
          else flow.fitView({ padding: 0.2, maxZoom: 1.1 });
        }, 250);
      })
      .catch((e) => setLoadError((e as Error).message));
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [processId]);

  const markDirty = () => {
    setDirty(true);
    setStatus(null);
  };

  const onConnect = useCallback(
    (c: Connection) => {
      if (c.source === c.target) return;
      const handle = c.sourceHandle || "out";
      setEdges((eds) => [
        // из одного выхода — только одно ребро: новое заменяет старое
        ...eds.filter((e) => !(e.source === c.source && (e.sourceHandle || "out") === handle)),
        { id: `e-${c.source}-${handle}`, source: c.source, sourceHandle: handle, target: c.target, targetHandle: "in", ...edgeStyle(handle) },
      ]);
      markDirty();
    },
    [setEdges],
  );

  const addBlock = (type: string, position?: { x: number; y: number }) => {
    const def = byType[type];
    if (!def) return;
    const params: Record<string, unknown> = {};
    def.params.forEach((p) => {
      if (p.default !== null && p.default !== undefined) params[p.name] = p.default;
    });
    let pos = position;
    if (!pos) {
      const rect = wrapper.current?.getBoundingClientRect();
      pos = flow.screenToFlowPosition({
        x: (rect?.left || 0) + (rect?.width || 600) / 2 - 110,
        y: (rect?.top || 0) + (rect?.height || 400) / 2 - 40,
      });
    }
    const id = newId();
    setNodes((nds) => [
      ...nds.map((n) => ({ ...n, selected: false })),
      { id, type: "block", position: pos!, data: { blockType: type, params }, selected: true },
    ]);
    markDirty();
  };

  const onDrop = (e: React.DragEvent) => {
    e.preventDefault();
    const type = e.dataTransfer.getData("application/rpa-block");
    if (type) addBlock(type, flow.screenToFlowPosition({ x: e.clientX - 110, y: e.clientY - 20 }));
  };

  const definition = () => fromFlow(nodes, edges, meta);

  const save = async (): Promise<boolean> => {
    if (!proc) return false;
    try {
      const p = await api<Process>(`/api/processes/${processId}`, {
        method: "PUT",
        json: { name: proc.name, description: proc.description, minutes_saved: proc.minutes_saved ?? 0, definition: definition() },
      });
      setProc({ ...p });
      setDirty(false);
      setStatus(`Сохранено, версия ${p.version}`);
      return true;
    } catch (e) {
      setStatus(`Ошибка сохранения: ${(e as Error).message}`);
      return false;
    }
  };

  const check = async () => {
    if (dirty && !(await save())) return;
    const r = await api<{ ok: boolean; errors: string[] }>(`/api/processes/${processId}/validate`, { method: "POST" });
    setErrors(r.errors);
    const bad = new Set(r.errors.map((e) => e.split(" ")[0]));
    setNodes((nds) => nds.map((n) => ({ ...n, data: { ...n.data, invalid: bad.has(n.id) } })));
    setStatus(r.ok ? "Ошибок не найдено" : null);
  };

  const run = async () => {
    if (dirty && !(await save())) return;
    setRunning(true);
  };

  // горячие клавиши: сохранить, копировать, вставить
  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      const mod = e.metaKey || e.ctrlKey;
      const inField = (e.target as HTMLElement).closest("input, textarea, select");
      if (mod && e.key.toLowerCase() === "s") {
        e.preventDefault();
        save();
      } else if (mod && e.key.toLowerCase() === "c" && !inField) {
        const sel = nodes.filter((n) => n.selected);
        const ids = new Set(sel.map((n) => n.id));
        clipboard.current = { nodes: sel, edges: edges.filter((ed) => ids.has(ed.source) && ids.has(ed.target)) };
      } else if (mod && e.key.toLowerCase() === "v" && !inField && clipboard.current?.nodes.length) {
        const map: Record<string, string> = {};
        const copies = clipboard.current.nodes
          .filter((n) => n.data.blockType !== "core.start")
          .map((n) => {
            map[n.id] = newId();
            return { ...n, id: map[n.id], selected: true, position: { x: n.position.x + 40, y: n.position.y + 40 }, data: { ...n.data, params: structuredClone(n.data.params) } };
          });
        const copyEdges = clipboard.current.edges
          .filter((ed) => map[ed.source] && map[ed.target])
          .map((ed) => ({ ...ed, id: `e-${map[ed.source]}-${ed.sourceHandle}`, source: map[ed.source], target: map[ed.target] }));
        setNodes((nds) => [...nds.map((n) => ({ ...n, selected: false })), ...copies]);
        setEdges((eds) => [...eds, ...copyEdges]);
        clipboard.current = { nodes: copies, edges: copyEdges };
        markDirty();
      }
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  });

  useEffect(() => {
    const warn = (e: BeforeUnloadEvent) => {
      if (dirty) e.preventDefault();
    };
    window.addEventListener("beforeunload", warn);
    return () => window.removeEventListener("beforeunload", warn);
  }, [dirty]);

  // подсветка отладки: текущий блок, пройденные, упавший
  useEffect(() => {
    const visited = new Set((debugState?.trace || []).map((t) => t.node));
    const live = debugState && (debugState.status === "running" || debugState.status === "paused");
    setNodes((nds) => nds.map((n) => {
      const dbg: BlockData["dbg"] = !debugState ? undefined
        : n.id === debugState.failed_node ? "failed"
        : live && n.id === debugState.node ? "current"
        : visited.has(n.id) ? "visited" : undefined;
      return n.data.dbg === dbg ? n : { ...n, data: { ...n.data, dbg } };
    }));
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [debugState]);

  const breakpoints = nodes.filter((n) => n.data.breakpoint).map((n) => n.id);
  const toggleBreakpoint = (id: string) =>
    setNodes((nds) => nds.map((n) => (n.id === id ? { ...n, data: { ...n.data, breakpoint: !n.data.breakpoint } } : n)));

  const applyFix = async (f: SelectorFix) => {
    if (dirty && !confirm("Есть несохранённые изменения — они будут потеряны. Применить?")) return;
    try {
      await api(`/api/selector-fixes/${f.id}/apply`, { method: "POST" });
      window.location.reload();
    } catch (e) {
      alert((e as Error).message);
    }
  };
  const dismissFix = async (f: SelectorFix) => {
    await api(`/api/selector-fixes/${f.id}/dismiss`, { method: "POST" });
    loadFixes();
  };

  const selected = nodes.filter((n) => n.selected);
  const current = selected.length === 1 ? selected[0] : null;

  const updateNode = (id: string, patch: Partial<BlockData>) => {
    setNodes((nds) => nds.map((n) => (n.id === id ? { ...n, data: { ...n.data, ...patch, invalid: false } } : n)));
    markDirty();
  };

  const knownVars = useMemo(() => {
    const s = new Set<string>(meta.variables.map((v) => v.name).filter(Boolean));
    s.add("last_error");
    nodes.forEach((n) => {
      byType[n.data.blockType]?.params.forEach((p) => {
        const v = n.data.params[p.name];
        if (p.kind === "variable" && typeof v === "string" && v) s.add(v);
      });
    });
    return [...s].sort();
  }, [nodes, meta, byType]);

  if (loadError) return <div className="page"><div className="error-box">{loadError}</div></div>;
  if (!proc) return <div className="page muted">Загрузка…</div>;

  return (
    <CatalogCtx.Provider value={byType}>
      <div className="designer">
        <div className="designer-bar">
          <a href="#/processes" className="link" onClick={(e) => { if (dirty && !confirm("Есть несохранённые изменения. Уйти?")) e.preventDefault(); }}>
            ← Процессы
          </a>
          <strong>{proc.name}</strong>
          <span className="muted">v{proc.version}{dirty ? " · не сохранено" : ""}</span>
          <span className="spacer" />
          {status && <span className="muted">{status}</span>}
          {fixes.length > 0 && <button className="warn-chip" onClick={() => setFixesOpen(true)}>Робот исправил селекторы: {fixes.length}</button>}
          <button className="secondary" onClick={() => setAssistOpen(!assistOpen)} title="Попросите изменить процесс или объяснить, что он делает">✨ Помощник</button>
          <button className="secondary" onClick={check}>Проверить</button>
          <button className="secondary" onClick={() => setDebugOpen(!debugOpen)}>🐞 Отладка</button>
          <button className="secondary" onClick={save} disabled={!dirty}>Сохранить</button>
          <button onClick={run}>▶ Запустить</button>
        </div>
        <div className="designer-body">
          <Palette catalog={catalog} onAdd={(t) => addBlock(t)} />
          <div className="canvas" ref={wrapper} onDrop={onDrop} onDragOver={(e) => e.preventDefault()}>
            <ReactFlow
              onNodeDoubleClick={(_, n) => toggleBreakpoint(n.id)}
              minZoom={0.15}
              nodes={nodes}
              edges={edges}
              nodeTypes={nodeTypes}
              onNodesChange={(ch) => {
                onNodesChange(ch);
                if (ch.some((c) => c.type === "position" || c.type === "remove")) markDirty();
              }}
              onEdgesChange={(ch) => {
                onEdgesChange(ch);
                if (ch.some((c) => c.type === "remove")) markDirty();
              }}
              onConnect={onConnect}
              deleteKeyCode={["Delete", "Backspace"]}
              fitView
              snapToGrid
              snapGrid={[10, 10]}
              defaultEdgeOptions={{ type: "smoothstep" }}
            >
              <Background gap={20} />
              <Controls />
              <MiniMap pannable zoomable />
            </ReactFlow>
            {debugOpen && (
              <DebugPanel
                processId={processId}
                definition={definition}
                breakpoints={breakpoints}
                onState={setDebugState}
                onClose={() => setDebugOpen(false)}
                onSaveTest={(t) => { setMeta({ ...meta, tests: [...(meta.tests || []), t] }); markDirty(); setStatus("Тест добавлен — сохраните процесс"); }}
              />
            )}
          </div>
          <aside className="inspector">
            {errors.length > 0 && (
              <div className="error-box">
                <strong>Ошибки проверки</strong>
                <ul>{errors.map((e) => <li key={e}>{e}</li>)}</ul>
              </div>
            )}
            {current ? (
              <NodeInspector
                node={current}
                def={byType[current.data.blockType]}
                onChange={(patch) => updateNode(current.id, patch)}
                onBreakpoint={() => toggleBreakpoint(current.id)}
                onDelete={() => {
                  setNodes((nds) => nds.filter((n) => n.id !== current.id));
                  setEdges((eds) => eds.filter((e) => e.source !== current.id && e.target !== current.id));
                  markDirty();
                }}
              />
            ) : selected.length > 1 ? (
              <p className="muted">Выбрано блоков: {selected.length}. Delete — удалить, Ctrl+C / Ctrl+V — копировать.</p>
            ) : (
              <ProcessSettings
                proc={proc}
                meta={meta}
                onChange={(p, m) => {
                  setProc(p);
                  setMeta(m);
                  markDirty();
                }}
                tests={
                  <TestsSection
                    processId={processId}
                    tests={meta.tests || []}
                    onChange={(t: TestCase[]) => { setMeta({ ...meta, tests: t }); markDirty(); }}
                    beforeRun={async () => definition()}
                  />
                }
              />
            )}
          </aside>
        </div>
        <datalist id="known-vars">{knownVars.map((v) => <option key={v} value={v} />)}</datalist>
        <datalist id="known-secrets">{secretNames.map((v) => <option key={v} value={v} />)}</datalist>
        {fixesOpen && (
          <div className="modal-backdrop" onClick={() => setFixesOpen(false)}>
            <div className="modal wide" onClick={(e) => e.stopPropagation()}>
              <h3>Самовосстановление селекторов</h3>
              <p className="muted small">Робот не нашёл элемент по старому селектору и сам подобрал новый. Проверьте и примените — появится новая версия процесса.</p>
              <table className="table compact">
                <thead><tr><th>Блок</th><th>Было → стало</th><th>Почему</th><th>Раз</th><th /></tr></thead>
                <tbody>
                  {fixes.map((f) => (
                    <tr key={f.id}>
                      <td><a href={`#/designer/${processId}?node=${f.node_id}`} onClick={() => setFixesOpen(false)}>{nodes.find((n) => n.id === f.node_id)?.data.label || f.node_id}</a></td>
                      <td className="code small"><s>{f.old}</s><br />{f.new}</td>
                      <td className="small">{f.reason}</td>
                      <td>{f.hits}</td>
                      <td className="actions">
                        <button className="small" onClick={() => applyFix(f)}>Применить</button>
                        <button className="secondary small" onClick={() => dismissFix(f)}>Отклонить</button>
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
              <div className="row end"><button className="secondary" onClick={() => setFixesOpen(false)}>Закрыть</button></div>
            </div>
          </div>
        )}
        {assistOpen && (
          <AssistPanel processId={processId} current={definition} onClose={() => setAssistOpen(false)}
            onApply={(def) => {
              setMeta({ ...def, variables: def.variables || [], outputs: def.outputs || [] });
              const f = toFlow(def);
              setNodes(f.nodes);
              setEdges(f.edges);
              markDirty();
              setStatus("Схема изменена помощником — проверьте и сохраните");
              setTimeout(() => flow.fitView({ padding: 0.2, maxZoom: 1.1 }), 100);
            }} />
        )}
        {running && (
          <RunDialog
            processId={processId}
            definition={definition()}
            envs={{ dev: proc.version, test: proc.test_version, prod: proc.prod_version }}
            defaultEnv="dev"
            onClose={() => setRunning(false)}
            onStarted={(job) => navigate(`/jobs/${job.id}`)}
          />
        )}
      </div>
    </CatalogCtx.Provider>
  );
}

type AssistMsg = { role: "user" | "assistant"; text: string; definition?: Definition | null;
  changes?: { added: string[]; removed: string[]; changed: string[]; edges_changed: number } | null; errors?: string[]; applied?: boolean };

function AssistPanel({ processId, current, onApply, onClose }: { processId: number; current: () => Definition;
  onApply: (d: Definition) => void; onClose: () => void }) {
  const [msgs, setMsgs] = useState<AssistMsg[]>([]);
  const [text, setText] = useState("");
  const [busy, setBusy] = useState(false);
  const send = async () => {
    const message = text.trim();
    if (!message) return;
    const history = msgs.map((m) => ({ role: m.role, text: m.text }));
    setMsgs((m) => [...m, { role: "user", text: message }]);
    setText("");
    setBusy(true);
    try {
      const r = await api<{ reply: string; definition: Definition | null; changes: AssistMsg["changes"]; errors: string[] }>(
        `/api/processes/${processId}/assist`, { method: "POST", json: { message, definition: current(), history } });
      setMsgs((m) => [...m, { role: "assistant", text: r.reply || "Готово.", definition: r.definition, changes: r.changes, errors: r.errors }]);
    } catch (e) {
      setMsgs((m) => [...m, { role: "assistant", text: "Ошибка: " + (e as Error).message }]);
    } finally { setBusy(false); }
  };
  const apply = (i: number) => {
    const d = msgs[i].definition;
    if (!d) return;
    onApply(d);
    setMsgs((m) => m.map((x, j) => (j === i ? { ...x, applied: true } : x)));
  };
  return (
    <div className="assist">
      <div className="assist-head"><b>✨ Помощник</b><span className="spacer" /><button className="secondary small" onClick={onClose}>Закрыть</button></div>
      <div className="assist-log">
        {msgs.length === 0 && <div className="muted small">Например: «добавь проверку ИНН перед созданием документа», «при ошибке отправь письмо ответственному», «объясни, что делает процесс», «почему упал последний запуск?». Изменения применяются к схеме только по кнопке; сохранить — как обычно.</div>}
        {msgs.map((m, i) => (
          <div key={i} className={"assist-msg " + m.role}>
            <div>{m.text}</div>
            {m.changes && (
              <div className="small muted assist-changes">
                {m.changes.added.length > 0 && <div>+ {m.changes.added.join(", ")}</div>}
                {m.changes.removed.length > 0 && <div>− {m.changes.removed.join(", ")}</div>}
                {m.changes.changed.length > 0 && <div>✎ {m.changes.changed.join(", ")}</div>}
                {m.changes.edges_changed > 0 && <div>связей изменено: {m.changes.edges_changed}</div>}
              </div>
            )}
            {m.errors && m.errors.length > 0 && <div className="small neg">Проверка: {m.errors.slice(0, 3).join("; ")}</div>}
            {m.definition && <button className="small" disabled={m.applied} onClick={() => apply(i)}>{m.applied ? "Применено" : "Применить к схеме"}</button>}
          </div>
        ))}
        {busy && <div className="muted small">Модель думает…</div>}
      </div>
      <div className="assist-input">
        <textarea rows={2} value={text} placeholder="Что изменить или объяснить?" onChange={(e) => setText(e.target.value)}
          onKeyDown={(e) => { if (e.key === "Enter" && (e.metaKey || e.ctrlKey)) send(); }} />
        <button onClick={send} disabled={busy || !text.trim()}>Отправить</button>
      </div>
    </div>
  );
}

function Palette({ catalog, onAdd }: { catalog: BlockDef[]; onAdd: (type: string) => void }) {
  const [q, setQ] = useState("");
  const groups = useMemo(() => {
    const s = q.trim().toLowerCase();
    const out: Record<string, BlockDef[]> = {};
    catalog
      .filter((b) => b.type !== "core.start")
      .filter((b) => !s || b.title.toLowerCase().includes(s) || b.type.includes(s) || b.description.toLowerCase().includes(s))
      .forEach((b) => (out[b.category] = [...(out[b.category] || []), b]));
    return out;
  }, [catalog, q]);
  return (
    <aside className="palette">
      <input placeholder="Поиск блока…" value={q} onChange={(e) => setQ(e.target.value)} />
      {Object.entries(groups).map(([cat, blocks]) => (
        <div key={cat} className="palette-group">
          <div className="palette-cat" style={{ color: CATEGORY_COLORS[cat] }}>{cat}</div>
          {blocks.map((b) => (
            <div
              key={b.type}
              className="palette-item"
              draggable
              title={b.description || b.type}
              onDragStart={(e) => e.dataTransfer.setData("application/rpa-block", b.type)}
              onDoubleClick={() => onAdd(b.type)}
            >
              <span className="dot" style={{ background: CATEGORY_COLORS[cat] }} />
              {b.title}
            </div>
          ))}
        </div>
      ))}
      <p className="muted small">Перетащите блок на холст или дважды щёлкните.</p>
    </aside>
  );
}

function NodeInspector({
  node,
  def,
  onChange,
  onDelete,
  onBreakpoint,
}: {
  node: BlockNode;
  def?: BlockDef;
  onChange: (patch: Partial<BlockData>) => void;
  onDelete: () => void;
  onBreakpoint: () => void;
}) {
  if (!def) return <div className="error-box">Неизвестный блок {node.data.blockType}</div>;
  const setParam = (name: string, value: unknown) => onChange({ params: { ...node.data.params, [name]: value } });
  return (
    <div className="inspector-form">
      <h3>{def.title}</h3>
      {def.description && <p className="muted small">{def.description}</p>}
      <label className="field">
        <span>Подпись на холсте</span>
        <input value={node.data.label || ""} placeholder="необязательно" onChange={(e) => onChange({ label: e.target.value })} />
      </label>
      {def.params.map((p) => (
        <ParamField key={p.name} p={p} value={node.data.params[p.name]} onChange={(v) => setParam(p.name, v)} />
      ))}
      {def.error_output && (
        <p className="muted small">
          Красная точка снизу — ветка «ошибка»: если её подключить, сбой блока не остановит процесс, текст ошибки будет в
          переменной <code>last_error</code>.
        </p>
      )}
      <label className="field checkbox">
        <input type="checkbox" checked={!!node.data.breakpoint} onChange={onBreakpoint} />
        <span>Точка останова при отладке <small className="muted">(или двойной щелчок по блоку)</small></span>
      </label>
      <MockEditor def={def} mock={node.data.mock} onChange={(mock) => onChange({ mock })} />
      <div className="muted small">id: {node.id} · {def.type}</div>
      {node.data.blockType !== "core.start" && (
        <button className="danger small" onClick={onDelete}>Удалить блок</button>
      )}
    </div>
  );
}

function ParamField({ p, value, onChange }: { p: ParamDef; value: unknown; onChange: (v: unknown) => void }) {
  const label = (
    <span>
      {p.label}
      {p.required && <b className="req"> *</b>}
    </span>
  );
  const v = value ?? "";
  let input;
  switch (p.kind) {
    case "boolean":
      return (
        <label className="field checkbox">
          <input type="checkbox" checked={value === true || value === "true"} onChange={(e) => onChange(e.target.checked)} />
          {label}
        </label>
      );
    case "select":
      input = (
        <select value={String(v)} onChange={(e) => onChange(e.target.value)}>
          {(p.options || []).map((o) => <option key={o} value={o}>{o}</option>)}
        </select>
      );
      break;
    case "code":
    case "text":
      input = (
        <textarea
          className={p.kind === "code" ? "code" : ""}
          rows={p.kind === "code" ? 12 : 4}
          spellCheck={false}
          value={String(v)}
          onChange={(e) => onChange(e.target.value)}
          onKeyDown={(e) => {
            if (p.kind === "code" && e.key === "Tab") {
              e.preventDefault();
              const t = e.currentTarget;
              const s = t.selectionStart;
              const next = t.value.slice(0, s) + "    " + t.value.slice(t.selectionEnd);
              onChange(next);
              requestAnimationFrame(() => t.setSelectionRange(s + 4, s + 4));
            }
          }}
        />
      );
      break;
    case "secret":
      input = <input list="known-secrets" placeholder="имя секрета" value={String(v)} onChange={(e) => onChange(e.target.value.trim())} />;
      break;
    case "variable":
      input = <input list="known-vars" value={String(v)} onChange={(e) => onChange(e.target.value.replace(/[^\p{L}\p{N}_]/gu, ""))} />;
      break;
    case "number":
      input = <input value={String(v)} inputMode="decimal" onChange={(e) => onChange(e.target.value)} />;
      break;
    case "expression":
      input = <input className="code" value={String(v)} spellCheck={false} onChange={(e) => onChange(e.target.value)} />;
      break;
    default:
      input = <input value={String(v)} onChange={(e) => onChange(e.target.value)} />;
  }
  return (
    <label className="field">
      {label}
      {input}
      {p.help && <small className="muted">{p.help}</small>}
    </label>
  );
}

function MockEditor({ def, mock, onChange }: { def: BlockDef; mock?: Mock; onChange: (m: Mock | undefined) => void }) {
  const [open, setOpen] = useState(!!mock);
  const [vars, setVars] = useState(mock?.vars ? JSON.stringify(mock.vars) : "");
  const [bad, setBad] = useState(false);
  if (def.type === "core.start" || def.type === "core.end") return null;
  const outputs = [...def.outputs.map((o) => o.name), ...(def.error_output ? ["error"] : [])];
  if (!open)
    return <button className="link small" onClick={() => setOpen(true)}>+ Заглушка для пробного запуска</button>;
  const set = (patch: Partial<Mock>) => {
    const next = { ...(mock || {}), ...patch };
    Object.keys(next).forEach((k) => (next as Record<string, unknown>)[k] === undefined && delete (next as Record<string, unknown>)[k]);
    onChange(next);
  };
  return (
    <fieldset className="mock-box">
      <legend>Заглушка (пробный запуск и тесты)</legend>
      <label className="field">
        <span>Выход</span>
        <select value={mock?.error ? "error" : mock?.output || ""} onChange={(e) => e.target.value === "error"
          ? set({ error: mock?.error || "Имитация сбоя", output: undefined })
          : set({ output: e.target.value || undefined, error: undefined })}>
          <option value="">по умолчанию</option>
          {outputs.map((o) => <option key={o} value={o}>{o === "error" ? "ошибка" : o}</option>)}
        </select>
      </label>
      {mock?.error !== undefined && (
        <label className="field"><span>Текст ошибки</span><input value={mock.error} onChange={(e) => set({ error: e.target.value })} /></label>
      )}
      <label className="field">
        <span>Переменные (JSON)</span>
        <textarea className={`code ${bad ? "invalid" : ""}`} rows={3} value={vars} placeholder='{"ответ": {"status": 200, "json": {"ok": true}}}'
          onChange={(e) => {
            setVars(e.target.value);
            if (!e.target.value.trim()) { setBad(false); set({ vars: undefined }); return; }
            try {
              const v = JSON.parse(e.target.value);
              setBad(false);
              set({ vars: v });
            } catch {
              setBad(true);
            }
          }} />
      </label>
      <button className="link small" onClick={() => { onChange(undefined); setVars(""); setOpen(false); }}>убрать заглушку</button>
    </fieldset>
  );
}

function ProcessSettings({ proc, meta, onChange, tests }: { proc: Process; meta: Definition; onChange: (p: Process, m: Definition) => void; tests: React.ReactNode }) {
  const vars = meta.variables;
  const setVars = (v: Definition["variables"]) => onChange(proc, { ...meta, variables: v });
  return (
    <div className="inspector-form">
      <h3>Процесс</h3>
      <label className="field">
        <span>Название</span>
        <input value={proc.name} onChange={(e) => onChange({ ...proc, name: e.target.value }, meta)} />
      </label>
      <label className="field">
        <span>Описание</span>
        <textarea rows={3} value={proc.description} onChange={(e) => onChange({ ...proc, description: e.target.value }, meta)} />
      </label>
      <label className="field">
        <span>Экономия ручного труда за запуск, минут</span>
        <input inputMode="numeric" value={String(proc.minutes_saved ?? 0)} onChange={(e) => onChange({ ...proc, minutes_saved: Number(e.target.value.replace(/\D/g, "")) || 0 }, meta)} />
        <small className="muted">Для аналитики: сколько времени сотрудник тратил на это вручную.</small>
      </label>
      <h4>Входные переменные</h4>
      <p className="muted small">Значения по умолчанию; при запуске их можно переопределить. Значение — текст или JSON (числа, списки).</p>
      {vars.map((v, i) => (
        <div className="row var-row" key={i}>
          <input placeholder="имя" value={v.name} onChange={(e) => setVars(vars.map((x, j) => (j === i ? { ...x, name: e.target.value.replace(/[^\p{L}\p{N}_]/gu, "") } : x)))} />
          <input placeholder="по умолчанию" value={showValue(v.default)} onChange={(e) => setVars(vars.map((x, j) => (j === i ? { ...x, default: parseValue(e.target.value) } : x)))} />
          <button className="link" title="Удалить" onClick={() => setVars(vars.filter((_, j) => j !== i))}>✕</button>
        </div>
      ))}
      <button className="secondary small" onClick={() => setVars([...vars, { name: "", default: "" }])}>+ Переменная</button>
      <label className="field">
        <span>Выходные переменные</span>
        <input
          placeholder="через запятую"
          value={meta.outputs.join(", ")}
          onChange={(e) => onChange(proc, { ...meta, outputs: e.target.value.split(",").map((s) => s.trim()).filter(Boolean) })}
        />
        <small className="muted">Их значения попадут в итог запуска.</small>
      </label>
      <h4>Надёжность</h4>
      <label className="field checkbox">
        <input type="checkbox" checked={!!meta.settings?.self_healing}
               onChange={(e) => onChange(proc, { ...meta, settings: { ...meta.settings, self_healing: e.target.checked } })} />
        <span>Самовосстановление селекторов</span>
      </label>
      <p className="muted small">
        Если элемент на странице или в окне не найден, робот подберёт похожий (по id, имени, тексту и подписи блока, при
        необходимости — с помощью модели ИИ), продолжит работу и предложит исправление здесь, в дизайнере.
      </p>
      <label className="field">
        <span>Видеозапись запусков</span>
        <select value={meta.settings?.record_video || "off"}
                onChange={(e) => onChange(proc, { ...meta, settings: { ...meta.settings, record_video: e.target.value as "off" | "on_failure" | "always" } })}>
          <option value="off">не записывать</option>
          <option value="on_failure">только неудачные запуски</option>
          <option value="always">все запуски</option>
        </select>
      </label>
      {(meta.settings?.record_video || "off") !== "off" && (
        <label className="field checkbox">
          <input type="checkbox" checked={!!meta.settings?.record_screen}
                 onChange={(e) => onChange(proc, { ...meta, settings: { ...meta.settings, record_screen: e.target.checked } })} />
          <span>Записывать весь экран (окна, Citrix, RDP)</span>
        </label>
      )}
      <p className="muted small">
        Браузер робота записывается всегда, когда запись включена; экран — через ffmpeg на машине робота.
        Видео появится в карточке запуска.
      </p>
      {tests}
      <Versions proc={proc} />
      <h4>Подсказки</h4>
      <ul className="muted small hints">
        <li>Пароли и ключи — в разделе «Секреты»: <code>{"{{ secret('имя') }}"}</code>, в журнале они скрываются.</li>
        <li>В любом текстовом параметре: <code>{"{{ выражение }}"}</code>, например <code>{"{{ row['Сумма'] * 2 }}"}</code>.</li>
        <li>Выход «Тело» цикла можно не замыкать: в конце ветки выполнение вернётся в цикл.</li>
        <li>Ctrl+S — сохранить, Ctrl+C / Ctrl+V — копировать блоки, Delete — удалить.</li>
      </ul>
    </div>
  );
}

type VersionInfo = { version: number; author: string; created_at: string; blocks: number };

type Envs = { dev: number; test: number | null; prod: number | null; four_eyes: { test: boolean; prod: boolean };
  pending: { id: number; env: string; version: number; requested_by: string; comment: string }[] };

function Versions({ proc }: { proc: Process }) {
  const [list, setList] = useState<VersionInfo[] | null>(null);
  const [envs, setEnvs] = useState<Envs | null>(null);
  const [diff, setDiff] = useState<{ a: number; b: number; d: ProcessDiff } | null>(null);
  const [msg, setMsg] = useState<string | null>(null);
  const load = () => {
    api<VersionInfo[]>(`/api/processes/${proc.id}/versions`).then(setList).catch(() => setList([]));
    api<Envs>(`/api/processes/${proc.id}/environments`).then(setEnvs).catch(() => setEnvs(null));
  };
  useEffect(() => {
    load();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [proc.version]);
  const restore = async (v: number) => {
    if (!confirm(`Вернуть процесс к версии ${v}? Текущая версия сохранится в истории.`)) return;
    await api(`/api/processes/${proc.id}/versions/${v}/restore`, { method: "POST" });
    window.location.reload();
  };
  const compare = async (a: number, b: number) => {
    try { setDiff({ a, b, d: await api<ProcessDiff>(`/api/processes/${proc.id}/diff?a=${a}&b=${b}`) }); }
    catch (e) { setMsg((e as Error).message); }
  };
  const release = async (env: "test" | "prod") => {
    const version = env === "test" ? proc.version : (envs?.test || proc.version);
    const comment = prompt(`Выложить v${version} в ${env === "test" ? "тест" : "прод"}. Комментарий (что изменилось):`, "");
    if (comment === null) return;
    try {
      const r = await api<{ status: string }>(`/api/processes/${proc.id}/releases`, { method: "POST", json: { env, version, comment } });
      setMsg(r.status === "pending" ? "Заявка создана — её подтверждает другой разработчик в разделе «Выкладка»." : `v${version} выложена в ${env === "test" ? "тест" : "прод"}.`);
      load();
    } catch (e) { setMsg((e as Error).message); }
  };
  const exportJson = async () => {
    const url = await fetchBlob(`/api/processes/${proc.id}/export`);
    const a = document.createElement("a");
    a.href = url;
    a.download = `${proc.name}.json`;
    a.click();
  };
  const badges = (v: number) => (
    <>{envs?.test === v && <span className="env-badge env-test">тест</span>}{envs?.prod === v && <span className="env-badge env-prod">прод</span>}</>
  );
  return (
    <>
      <h4>Окружения</h4>
      {envs && (
        <div className="envs small">
          <div>Разработка: <b>v{envs.dev}</b> · тест: <b>{envs.test ? `v${envs.test}` : "—"}</b> · прод: <b>{envs.prod ? `v${envs.prod}` : "—"}</b></div>
          {envs.pending.map((r) => (
            <div key={r.id} className="muted">⏳ заявка: v{r.version} → {r.env === "prod" ? "прод" : "тест"} ({r.requested_by}) — <a href="#/releases">рассмотреть</a></div>
          ))}
          <div className="row">
            <button className="secondary small" disabled={envs.test === proc.version} onClick={() => release("test")}>В тест v{proc.version}</button>
            <button className="small" disabled={!(envs.test || proc.version) || envs.prod === (envs.test || proc.version)} onClick={() => release("prod")}>
              В прод v{envs.test || proc.version}{envs.four_eyes.prod ? " (с подтверждением)" : ""}
            </button>
          </div>
          {envs.prod && envs.prod !== proc.version && <button className="link small" onClick={() => compare(envs.prod!, proc.version)}>что изменилось с прода (v{envs.prod} → v{proc.version})</button>}
          <div className="muted">Расписания, очереди, триггеры и API запускают версию из прода, если она есть.</div>
        </div>
      )}
      {msg && <div className="info-box small">{msg}</div>}
      <h4>Версии</h4>
      <div className="versions">
        {(list || []).slice(0, 8).map((v) => (
          <div key={v.version} className="row small">
            <b>v{v.version}</b>{badges(v.version)}
            <span className="muted">{fmtTime(v.created_at)} · {v.author || "—"}</span>
            <span className="spacer" />
            {v.version !== proc.version && <button className="link small" onClick={() => compare(v.version, proc.version)}>сравнить</button>}
            {v.version !== proc.version && <button className="link small" onClick={() => restore(v.version)}>вернуть</button>}
          </div>
        ))}
      </div>
      <button className="secondary small" onClick={exportJson}>⬇ Экспорт JSON</button>
      {diff && (
        <div className="modal-backdrop" onClick={() => setDiff(null)}>
          <div className="modal wide" onClick={(e) => e.stopPropagation()}>
            <h3>Что изменилось: v{diff.a} → v{diff.b}</h3>
            <DiffView d={diff.d} />
            <div className="row end"><button className="secondary" onClick={() => setDiff(null)}>Закрыть</button></div>
          </div>
        </div>
      )}
    </>
  );
}
