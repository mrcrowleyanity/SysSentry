import React, { useEffect, useMemo, useState, useCallback } from "react";
import axios from "axios";
import {
  Activity,
  Bell,
  Circuitry as CircuitBoard,
  Cpu,
  Database,
  Gauge,
  HardDrive,
  HardDrives,
  Lightning,
  ListMagnifyingGlass,
  MagnifyingGlass,
  MonitorPlay,
  Power,
  ShieldCheck,
  Sparkle,
  Stack,
  WarningOctagon,
  ArrowsClockwise,
  Plug,
  PlugsConnected,
  Plugs,
  Brain,
  Terminal,
  Memory,
  GameController,
  Wrench,
  ListChecks,
  Eye,
  X,
  CaretRight,
  Detective,
  CheckCircle,
  XCircle,
  CircleNotch,
  Heartbeat,
  Thermometer,
  Network,
  BatteryHigh,
  ShieldWarning,
} from "@phosphor-icons/react";

const BACKEND_URL = process.env.REACT_APP_BACKEND_URL;
const API = `${BACKEND_URL}/api`;

const api = axios.create({ baseURL: API, timeout: 90000 });

/* -------------------------------------------------------------------------- */
/* Utility components                                                         */
/* -------------------------------------------------------------------------- */

const SeverityPill = ({ severity }) => {
  const sev = (severity || "info").toLowerCase();
  const label = sev.toUpperCase();
  return (
    <span
      data-testid={`severity-pill-${sev}`}
      className={`px-2 py-[2px] text-[10px] font-bold tracking-[0.18em] font-mono border bg-sev-${sev} sev-${sev}`}
      style={{ borderRadius: 2 }}
    >
      {label}
    </span>
  );
};

/* Action urgency on AI diagnosis / investigation results. Separate from
   SeverityPill: severity keeps driving event-list filtering/coloring. */
const URGENCY_META = {
  act_now: {
    label: "Take action now",
    color: "#FF3B30",
    bg: "rgba(255, 59, 48, 0.10)",
    border: "rgba(255, 59, 48, 0.35)",
  },
  act_soon: {
    label: "Address soon",
    color: "#FF9F0A",
    bg: "rgba(255, 159, 10, 0.10)",
    border: "rgba(255, 159, 10, 0.35)",
  },
  monitor: {
    label: "Keep an eye on it",
    color: "#FFD60A",
    bg: "rgba(255, 214, 10, 0.08)",
    border: "rgba(255, 214, 10, 0.30)",
  },
  ignore: {
    label: "Safe to ignore",
    color: "#32D74B",
    bg: "rgba(50, 215, 75, 0.08)",
    border: "rgba(50, 215, 75, 0.30)",
  },
};

const UrgencyBadge = ({ urgency, reason }) => {
  const key = (urgency || "").toLowerCase();
  const meta = URGENCY_META[key];
  if (!meta) return null; // older records without urgency: render nothing
  return (
    <div data-testid="urgency-block">
      <span
        data-testid={`urgency-badge-${key}`}
        className="inline-block px-2.5 py-1 text-[11px] font-bold tracking-[0.14em] font-mono border uppercase"
        style={{ borderRadius: 2, color: meta.color, background: meta.bg, borderColor: meta.border }}
      >
        {meta.label}
      </span>
      {reason && (
        <div className="text-[11px] mt-1" style={{ color: "var(--text-2)" }} data-testid="urgency-reason">
          {reason}
        </div>
      )}
    </div>
  );
};

const Overline = ({ children, icon: Icon, action }) => (
  <div className="flex items-center justify-between mb-3">
    <div className="flex items-center gap-2 overline">
      {Icon && <Icon size={12} weight="bold" />}
      <span>{children}</span>
    </div>
    {action}
  </div>
);

const StatTile = ({ label, value, sub, accent = "var(--accent)", testid, onClick }) => {
  const interactive = typeof onClick === "function";
  return (
    <div
      className={`card-flat p-4 ${interactive ? "cursor-pointer hover:border-[var(--accent)]" : ""}`}
      data-testid={testid}
      onClick={onClick}
      role={interactive ? "button" : undefined}
      tabIndex={interactive ? 0 : undefined}
      onKeyDown={(e) => { if (interactive && (e.key === "Enter" || e.key === " ")) onClick(e); }}
      style={{ transition: "border-color 200ms, transform 200ms" }}
    >
      <div className="overline">{label}</div>
      <div className="font-display text-3xl mt-2" style={{ color: accent }}>
        {value}
      </div>
      {sub && <div className="text-xs mt-1" style={{ color: "var(--text-1)" }}>{sub}</div>}
    </div>
  );
};

const Bar = ({ value = 0, color }) => (
  <div className="w-full h-1.5 mt-2" style={{ background: "var(--bg-2)" }}>
    <div
      className="h-full transition-all duration-500"
      style={{
        width: `${Math.min(100, Math.max(0, value))}%`,
        background: color || "var(--accent)",
      }}
    />
  </div>
);

/* -------------------------------------------------------------------------- */
/* Header                                                                     */
/* -------------------------------------------------------------------------- */
const Header = ({ agent, score, onRefresh, onSeed }) => {
  const connected = agent?.connected;
  return (
    <header
      data-testid="app-header"
      className="sticky top-0 z-50 w-full"
      style={{ background: "var(--header)", borderBottom: "1px solid var(--header-edge)" }}
    >
      <div className="px-6 py-3 flex items-center gap-6">
        <div className="flex items-center gap-3">
          <div
            className="w-9 h-9 flex items-center justify-center"
            style={{
              background: "var(--bg-0)",
              border: "1px solid var(--accent)",
              borderRadius: 2,
            }}
          >
            <ShieldCheck size={20} weight="duotone" color="var(--accent)" />
          </div>
          <div>
            <div className="font-display font-black text-lg leading-none glow-text" style={{ color: "var(--accent)" }}>
              SysSentry<span style={{ color: "var(--text-0)" }}>·AI</span>
            </div>
            <div className="overline mt-1" style={{ color: "rgba(229,236,233,0.6)" }}>
              Windows Diagnostic Console
            </div>
          </div>
        </div>

        <div className="flex-1" />

        <div
          className="hidden md:flex items-center gap-2 px-3 py-1.5"
          style={{ background: "rgba(0,0,0,0.25)", border: "1px solid var(--header-edge)", borderRadius: 2 }}
          data-testid="agent-status-pill"
        >
          <span className={`pulse-dot ${connected ? "" : "off"}`} />
          <span className="font-mono text-[11px] tracking-[0.14em]" style={{ color: connected ? "var(--accent)" : "var(--text-1)" }}>
            HELPER AGENT · {connected ? "ONLINE" : "OFFLINE"}
          </span>
          {agent?.hostname && (
            <span className="font-mono text-[11px]" style={{ color: "var(--text-1)" }}>
              · {agent.hostname}
            </span>
          )}
        </div>

        {score != null && (
          <div className="hidden md:flex items-center gap-3 px-3 py-1.5" style={{ background: "rgba(0,0,0,0.25)", border: "1px solid var(--header-edge)", borderRadius: 2 }}>
            <span className="overline" style={{ color: "rgba(229,236,233,0.7)" }}>Health</span>
            <span data-testid="health-score-header" className="font-display font-black text-xl" style={{ color: scoreColor(score) }}>
              {score}
            </span>
          </div>
        )}

        <button data-testid="seed-demo-btn" onClick={onSeed} className="btn secondary">
          <Sparkle size={14} weight="bold" /> Demo Data
        </button>
        <button data-testid="refresh-btn" onClick={onRefresh} className="btn">
          <ArrowsClockwise size={14} weight="bold" /> Refresh
        </button>
      </div>
    </header>
  );
};

const scoreColor = (s) => {
  if (s == null) return "var(--text-1)";
  if (s >= 85) return "var(--accent)";
  if (s >= 70) return "#9DEEC1";
  if (s >= 50) return "var(--warn)";
  return "var(--crit)";
};

/* -------------------------------------------------------------------------- */
/* Sidebar nav                                                                */
/* -------------------------------------------------------------------------- */
const NAV = [
  { key: "overview",  label: "Overview",   icon: Gauge },
  { key: "events",    label: "Event Logs", icon: ListMagnifyingGlass },
  { key: "hardware",  label: "Hardware Health", icon: Heartbeat },
  { key: "optimize",  label: "Optimize",   icon: Wrench },
  { key: "specs",     label: "Spec Advisor", icon: GameController },
  { key: "agent",     label: "Helper Agent", icon: Plug },
];

const Sidebar = ({ active, setActive }) => (
  <aside
    data-testid="sidebar"
    className="hidden md:flex flex-col w-56 shrink-0 py-6 px-3 gap-1 border-r"
    style={{ borderColor: "var(--border)", background: "var(--bg-0)", minHeight: "calc(100vh - 64px)" }}
  >
    <div className="overline px-3 mb-3">Console</div>
    {NAV.map((n) => {
      const Icon = n.icon;
      const isActive = active === n.key;
      return (
        <button
          key={n.key}
          data-testid={`nav-${n.key}`}
          onClick={() => setActive(n.key)}
          className="flex items-center gap-3 px-3 py-2 text-left transition-all"
          style={{
            color: isActive ? "var(--accent)" : "var(--text-0)",
            background: isActive ? "var(--accent-soft)" : "transparent",
            borderLeft: `2px solid ${isActive ? "var(--accent)" : "transparent"}`,
            fontFamily: "Chivo, sans-serif",
            fontWeight: isActive ? 700 : 500,
            fontSize: 13,
            letterSpacing: "0.02em",
          }}
        >
          <Icon size={16} weight={isActive ? "fill" : "regular"} />
          {n.label}
        </button>
      );
    })}
    <div className="flex-1" />
    <div className="px-3 py-3 mt-2" style={{ borderTop: "1px solid var(--border)" }}>
      <div className="overline mb-2">Powered by</div>
      <div className="flex items-center gap-2 text-xs font-mono" style={{ color: "var(--text-1)" }}>
        <Brain size={14} weight="duotone" /> Claude Sonnet 4.5
      </div>
    </div>
  </aside>
);

/* -------------------------------------------------------------------------- */
/* Overview                                                                   */
/* -------------------------------------------------------------------------- */
const Overview = ({ metrics, scoreData, eventsSummary, onJump }) => {
  const cpu = metrics?.cpu || {};
  const mem = metrics?.memory || {};
  const disks = metrics?.disks || [];
  const sc = scoreData?.score ?? null;

  return (
    <div className="grid grid-cols-1 lg:grid-cols-3 gap-4 lg:gap-6">
      {/* Health */}
      <div className="card p-5 lg:col-span-1 scan-line" data-testid="overview-health-card">
        <Overline icon={ShieldCheck}>System Health</Overline>
        <div className="flex items-center gap-5">
          <div className="gauge w-28 h-28" style={{ "--val": sc ?? 0, "--color": scoreColor(sc) }}>
            <div className="gauge-inner">
              <div className="font-display font-black text-3xl glow-text" style={{ color: scoreColor(sc) }}>
                {sc ?? "—"}
              </div>
              <div className="overline">/100</div>
            </div>
          </div>
          <div className="flex-1">
            <div className="text-sm font-display font-bold uppercase tracking-[0.18em]" style={{ color: scoreColor(sc) }}>
              {scoreData?.status || "—"}
            </div>
            <ul className="mt-3 space-y-1 text-xs scroll max-h-28 overflow-auto pr-2" style={{ color: "var(--text-1)" }}>
              {(scoreData?.factors || []).slice(0, 6).map((f, i) => (
                <li key={i} className="flex justify-between gap-2">
                  <span>· {f.name}</span>
                  <span className="font-mono sev-warning">{f.delta}</span>
                </li>
              ))}
              {(!scoreData?.factors || scoreData.factors.length === 0) && (
                <li style={{ color: "var(--text-2)" }}>No issues detected.</li>
              )}
            </ul>
          </div>
        </div>
      </div>

      {/* CPU / Memory */}
      <div className="card p-5" data-testid="overview-cpu-card">
        <Overline icon={Cpu}>CPU</Overline>
        <div className="font-display text-2xl truncate" title={cpu.name}>
          {cpu.name || "—"}
        </div>
        <div className="text-xs mt-1" style={{ color: "var(--text-1)" }}>
          {cpu.cores ? `${cpu.cores}c / ${cpu.threads}t` : "—"} ·{" "}
          {cpu.frequency_mhz ? `${(cpu.frequency_mhz / 1000).toFixed(2)} GHz` : ""}
        </div>
        <div className="flex items-baseline justify-between mt-4">
          <span className="overline">Usage</span>
          <span className="font-mono text-lg" style={{ color: cpu.usage_percent > 80 ? "var(--crit)" : "var(--accent)" }}>
            {cpu.usage_percent != null ? `${cpu.usage_percent.toFixed(1)}%` : "—"}
          </span>
        </div>
        <Bar value={cpu.usage_percent || 0} color={cpu.usage_percent > 80 ? "var(--crit)" : "var(--accent)"} />

        <div className="divider-h my-4" />

        <Overline icon={Memory}>Memory</Overline>
        <div className="flex items-baseline justify-between">
          <span className="font-mono text-lg" style={{ color: mem.used_percent > 85 ? "var(--crit)" : "var(--accent)" }}>
            {mem.used_percent != null ? `${mem.used_percent.toFixed(0)}%` : "—"}
          </span>
          <span className="text-xs" style={{ color: "var(--text-1)" }}>
            {mem.available_gb != null ? `${mem.available_gb.toFixed(1)} / ${mem.total_gb?.toFixed(1)} GB free` : "—"}
          </span>
        </div>
        <Bar value={mem.used_percent || 0} color={mem.used_percent > 85 ? "var(--crit)" : "var(--accent)"} />
      </div>

      {/* Disks + GPU */}
      <div className="card p-5" data-testid="overview-disks-card">
        <Overline icon={HardDrives}>Storage</Overline>
        <div className="space-y-3">
          {disks.length === 0 && (
            <div className="text-xs" style={{ color: "var(--text-2)" }}>No disk data yet.</div>
          )}
          {disks.map((d) => (
            <div key={d.mount}>
              <div className="flex justify-between text-xs">
                <span className="font-mono">{d.mount}</span>
                <span className="font-mono" style={{ color: d.used_percent > 85 ? "var(--crit)" : "var(--text-0)" }}>
                  {d.used_percent.toFixed(0)}% · {d.free_gb.toFixed(0)} GB free
                </span>
              </div>
              <Bar value={d.used_percent} color={d.used_percent > 85 ? "var(--crit)" : d.used_percent > 70 ? "var(--warn)" : "var(--accent)"} />
            </div>
          ))}
        </div>
        <div className="divider-h my-4" />
        <Overline icon={CircuitBoard}>GPU</Overline>
        <div className="text-sm font-display truncate" title={metrics?.gpu?.name}>
          {metrics?.gpu?.name || "—"}
        </div>
        {/* VRAM */}
        {(metrics?.gpu?.vram_total_gb || metrics?.gpu?.vram_gb) ? (
          <div className="text-xs mt-1 font-mono" style={{ color: "var(--text-1)" }}>
            {metrics.gpu.vram_used_gb != null
              ? `${metrics.gpu.vram_used_gb.toFixed(1)} / ${(metrics.gpu.vram_total_gb || metrics.gpu.vram_gb).toFixed(1)} GB VRAM`
              : `${(metrics.gpu.vram_total_gb || metrics.gpu.vram_gb).toFixed(1)} GB VRAM`}
            {metrics.gpu.driver_version ? ` · driver ${metrics.gpu.driver_version}` : ""}
          </div>
        ) : (
          <div className="text-xs mt-1" style={{ color: "var(--text-2)" }}>
            VRAM unavailable (helper agent needs nvidia-smi)
          </div>
        )}
        {/* Live util + temp (new in Tier 2) */}
        {(metrics?.gpu?.usage_percent != null || metrics?.gpu?.temp_c != null) && (
          <>
            <div className="flex items-baseline justify-between mt-3">
              <span className="overline">Usage</span>
              <span className="font-mono text-lg" style={{ color: metrics.gpu.usage_percent > 90 ? "var(--crit)" : "var(--accent)" }}>
                {metrics.gpu.usage_percent != null ? `${metrics.gpu.usage_percent.toFixed(0)}%` : "—"}
              </span>
            </div>
            <Bar value={metrics?.gpu?.usage_percent || 0} color={metrics?.gpu?.usage_percent > 90 ? "var(--crit)" : "var(--accent)"} />
            {metrics?.gpu?.temp_c != null && (
              <div className="flex items-baseline justify-between mt-3">
                <span className="overline flex items-center gap-1"><Thermometer size={11} weight="bold" /> Temp</span>
                <span className="font-mono text-sm" style={{
                  color: metrics.gpu.temp_c >= 90 ? "var(--crit)" : metrics.gpu.temp_c >= 80 ? "var(--warn)" : "var(--accent)",
                }}>
                  {metrics.gpu.temp_c.toFixed(0)}°C
                </span>
              </div>
            )}
          </>
        )}
      </div>

      {/* Event summary tiles — clickable, navigate to Event Logs pre-filtered */}
      <div className="lg:col-span-3 grid grid-cols-2 md:grid-cols-4 gap-4">
        <StatTile testid="tile-critical" label="Critical · 24h" value={eventsSummary.critical} sub="reboots, hardware, BSOD" accent="var(--crit)" onClick={() => onJump("events", { severity: "critical" })} />
        <StatTile testid="tile-error" label="Errors · 24h" value={eventsSummary.error} sub="crashes, services" accent="#FF6B5A" onClick={() => onJump("events", { severity: "error" })} />
        <StatTile testid="tile-warning" label="Warnings · 24h" value={eventsSummary.warning} sub="permissions, network" accent="var(--warn)" onClick={() => onJump("events", { severity: "warning" })} />
        <StatTile testid="tile-info" label="Info Events" value={eventsSummary.info} sub="installs, updates" accent="var(--info)" onClick={() => onJump("events", { severity: "info" })} />
      </div>

      {/* Quick actions */}
      <div className="lg:col-span-3 card p-5" data-testid="overview-quick-actions">
        <Overline icon={Lightning}>Quick Actions</Overline>
        <div className="flex flex-wrap gap-3">
          <button data-testid="qa-events" className="btn secondary" onClick={() => onJump("events")}>
            <ListMagnifyingGlass size={14} /> View Event Logs
          </button>
          <button data-testid="qa-optimize" className="btn secondary" onClick={() => onJump("optimize")}>
            <Wrench size={14} /> Run AI Optimization
          </button>
          <button data-testid="qa-specs" className="btn secondary" onClick={() => onJump("specs")}>
            <GameController size={14} /> Spec Advisor
          </button>
          <button data-testid="qa-agent" className="btn secondary" onClick={() => onJump("agent")}>
            <Plug size={14} /> Connect Helper Agent
          </button>
        </div>
      </div>
    </div>
  );
};

/* -------------------------------------------------------------------------- */
/* Event Logs                                                                 */
/* -------------------------------------------------------------------------- */
const EventsView = ({ events, refresh, onDiagnose, diagnosing, onInvestigate, investigating, agentConnected, initialSeverity, onConsumedInitialSeverity }) => {
  const [severity, setSeverity] = useState(initialSeverity || "all");
  const [logName, setLogName] = useState("all");
  const [search, setSearch] = useState("");
  const [selectedId, setSelectedId] = useState(null);
  const [showBenign, setShowBenign] = useState(false);

  // If the parent passed in an initial severity (e.g. from clicking an Overview
  // tile), apply it once and tell the parent to clear it so subsequent visits
  // don't keep snapping back.
  const initialSevRef = React.useRef(initialSeverity);
  useEffect(() => {
    if (initialSevRef.current) {
      const v = initialSevRef.current;
      initialSevRef.current = null;
      setSeverity(v);
      onConsumedInitialSeverity?.();
    }
  }, [onConsumedInitialSeverity]);

  // Re-resolve the selected event from the latest events list so investigation
  // progress / diagnosis updates show up live without a manual refresh.
  const selected = useMemo(
    () => events.find((e) => e.id === selectedId) || null,
    [events, selectedId],
  );

  const benignCount = useMemo(() => events.filter((e) => e.benign).length, [events]);

  const filtered = useMemo(() => {
    return events.filter((e) => {
      if (!showBenign && e.benign) return false;
      if (severity !== "all" && e.severity_bucket !== severity) return false;
      if (logName !== "all" && e.log_name !== logName) return false;
      if (search) {
        const s = search.toLowerCase();
        if (
          !e.message.toLowerCase().includes(s) &&
          !e.source.toLowerCase().includes(s) &&
          !String(e.event_id).includes(s)
        )
          return false;
      }
      return true;
    });
  }, [events, severity, logName, search, showBenign]);

  const open = (ev) => setSelectedId(ev.id);

  return (
    <div className="grid grid-cols-1 lg:grid-cols-5 gap-4 lg:gap-6">
      <div className="lg:col-span-3 card p-5" data-testid="events-list-card">
        <Overline icon={ListMagnifyingGlass} action={
          <button className="btn ghost" data-testid="events-refresh" onClick={refresh}>
            <ArrowsClockwise size={12} /> Refresh
          </button>
        }>
          Live Event Stream
        </Overline>

        <div className="flex flex-wrap gap-2 mb-4">
          <div className="relative">
            <MagnifyingGlass size={14} className="absolute left-3 top-1/2 -translate-y-1/2" color="var(--text-2)" />
            <input
              data-testid="events-search-input"
              className="input pl-8 w-56"
              placeholder="search message / event id / source"
              value={search}
              onChange={(e) => setSearch(e.target.value)}
            />
          </div>
          <select data-testid="events-severity-select" className="select" value={severity} onChange={(e) => setSeverity(e.target.value)}>
            <option value="all">All Severities</option>
            <option value="critical">Critical</option>
            <option value="error">Error</option>
            <option value="warning">Warning</option>
            <option value="info">Info</option>
          </select>
          <select data-testid="events-log-select" className="select" value={logName} onChange={(e) => setLogName(e.target.value)}>
            <option value="all">All Logs</option>
            <option value="System">System</option>
            <option value="Application">Application</option>
            <option value="Security">Security</option>
          </select>
          <label
            className="flex items-center gap-1.5 text-xs cursor-pointer select-none"
            style={{ color: "var(--text-1)" }}
            title="Known-benign Windows noise (e.g. DCOM 10016) is collected but hidden by default."
          >
            <input
              type="checkbox"
              data-testid="events-show-benign-toggle"
              checked={showBenign}
              onChange={(e) => setShowBenign(e.target.checked)}
            />
            Show benign ({benignCount})
          </label>
        </div>

        <div className="scroll overflow-auto" style={{ maxHeight: "62vh" }}>
          {filtered.length === 0 && (
            <div className="text-center py-10" style={{ color: "var(--text-2)" }}>
              No events match your filters. Connect the helper agent or load demo data.
            </div>
          )}
          <ul className="space-y-2" data-testid="events-list">
            {filtered.map((e) => (
              <li
                key={e.id}
                data-testid={`event-row-${e.id}`}
                onClick={() => open(e)}
                className={`row-enter cursor-pointer p-3 border bg-sev-${e.severity_bucket} transition-all${e.benign ? " opacity-50" : ""}`}
                style={{ borderRadius: 2 }}
              >
                <div className="flex items-center justify-between gap-3">
                  <div className="flex items-center gap-3 min-w-0">
                    <SeverityPill severity={e.severity_bucket} />
                    <span className="font-mono text-[11px]" style={{ color: "var(--text-1)" }}>
                      {new Date(e.time_created).toLocaleString()}
                    </span>
                    <span className="kbd">{e.log_name}</span>
                    <span className="kbd">EID {e.event_id}</span>
                    {e.benign && (
                      <span
                        className="px-1.5 text-[9px] font-mono uppercase tracking-[0.14em] border"
                        style={{ borderRadius: 2, color: "var(--text-2)", borderColor: "var(--text-2)" }}
                        data-testid="benign-tag"
                      >
                        benign
                      </span>
                    )}
                  </div>
                  <div className="flex items-center gap-2">
                    {e.diagnosis && <span className="overline sev-success">AI ✓</span>}
                    <CaretRight size={14} color="var(--text-2)" />
                  </div>
                </div>
                <div className="mt-2 font-display font-bold text-sm truncate">{e.source}</div>
                <div className="mt-1 text-xs line-clamp-2" style={{ color: "var(--text-1)" }}>{e.message}</div>
              </li>
            ))}
          </ul>
        </div>
      </div>

      {/* Detail panel */}
      <div className="lg:col-span-2 card p-5" data-testid="event-detail-panel">
        {!selected && (
          <div className="h-full min-h-[300px] flex flex-col items-center justify-center text-center" style={{ color: "var(--text-2)" }}>
            <Eye size={32} weight="duotone" />
            <div className="mt-3 overline">Select an event</div>
            <p className="mt-2 text-sm max-w-xs">
              Click any event on the left to see the AI-translated explanation and
              recommended fix.
            </p>
          </div>
        )}

        {selected && (
          <EventDetail
            ev={selected}
            close={() => setSelectedId(null)}
            onDiagnose={(provider) => onDiagnose(selected.id, provider)}
            diagnosing={diagnosing === selected.id}
            onInvestigate={(provider) => onInvestigate(selected.id, provider)}
            investigating={investigating === selected.id}
            agentConnected={agentConnected}
          />
        )}
      </div>
    </div>
  );
};

const EventDetail = ({ ev, close, onDiagnose, diagnosing, onInvestigate, investigating, agentConnected }) => {
  return (
    <div>
      <div className="flex items-start justify-between gap-3">
        <div className="min-w-0">
          <Overline icon={WarningOctagon}>Event Detail</Overline>
          <div className="font-display font-bold text-base">{ev.source}</div>
          <div className="mt-1 flex items-center gap-2 flex-wrap">
            <SeverityPill severity={ev.severity_bucket} />
            <span className="kbd">{ev.log_name}</span>
            <span className="kbd">EID {ev.event_id}</span>
            <span className="font-mono text-[11px]" style={{ color: "var(--text-1)" }}>
              {new Date(ev.time_created).toLocaleString()}
            </span>
          </div>
        </div>
        <button className="btn ghost" data-testid="event-detail-close" onClick={close}>
          <X size={14} />
        </button>
      </div>

      <div className="mt-4 p-3 font-mono text-[11px] scroll overflow-auto" style={{
        background: "var(--bg-2)", border: "1px solid var(--border)", borderRadius: 2, maxHeight: 160, whiteSpace: "pre-wrap"
      }}>
        {ev.message}
      </div>

      <div className="divider-h my-4" />

      <Overline icon={Brain}>AI Diagnosis</Overline>

      <div className="flex flex-wrap items-center gap-2 mb-3">
        <button
          className="btn"
          data-testid="diagnose-btn"
          disabled={diagnosing}
          onClick={() => onDiagnose("anthropic")}
        >
          {diagnosing ? <><Sparkle size={14} /> Diagnosing…</> : <><Sparkle size={14} /> Translate & Diagnose</>}
        </button>
        <button
          className="btn secondary"
          data-testid="investigate-btn"
          disabled={investigating}
          onClick={() => onInvestigate("anthropic")}
          title={agentConnected ? "AI selects read-only checks; helper agent runs them; AI synthesizes root cause." : "Helper agent offline — only server-side checks will run."}
        >
          {investigating ? <><Detective size={14} /> Investigating…</> : <><Detective size={14} /> Investigate</>}
        </button>
      </div>

      {ev.diagnosis ? (
        <div className="space-y-4">
          <UrgencyBadge urgency={ev.diagnosis.urgency} reason={ev.diagnosis.urgency_reason} />
          <div>
            <div className="overline mb-1">Plain English</div>
            <div className="text-sm">{ev.diagnosis.plain_english}</div>
          </div>
          <div>
            <div className="overline mb-1">Likely Cause</div>
            <div className="text-sm" style={{ color: "var(--text-1)" }}>{ev.diagnosis.likely_cause}</div>
          </div>
          <div>
            <div className="overline mb-1">Recommended Actions</div>
            <ol className="space-y-2 mt-1">
              {(ev.diagnosis.recommended_actions || []).map((a, i) => (
                <li key={i} className="flex gap-3 text-sm">
                  <span className="font-mono sev-success">{String(i + 1).padStart(2, "0")}</span>
                  <span>{a}</span>
                </li>
              ))}
            </ol>
          </div>
          {(ev.diagnosis.references || []).length > 0 && (
            <div>
              <div className="overline mb-1">References</div>
              <ul className="space-y-1">
                {ev.diagnosis.references.map((r, i) => (
                  <li key={i} className="text-xs font-mono" style={{ color: "var(--text-1)" }}>{r}</li>
                ))}
              </ul>
            </div>
          )}
          <div className="text-[10px] font-mono" style={{ color: "var(--text-2)" }}>
            {ev.diagnosis.model_used} · {new Date(ev.diagnosis.generated_at).toLocaleString()}
          </div>
        </div>
      ) : (
        <div className="text-xs" style={{ color: "var(--text-2)" }}>
          No diagnosis yet. Click <span className="kbd">Translate & Diagnose</span> to ask the AI to explain this
          in plain English and recommend a fix.
        </div>
      )}

      {ev.investigation && (
        <>
          <div className="divider-h my-5" />
          <InvestigationSection inv={ev.investigation} />
        </>
      )}
    </div>
  );
};


const CHECK_STATUS_ICON = {
  done: { Icon: CheckCircle, color: "var(--accent)" },
  failed: { Icon: XCircle, color: "var(--crit)" },
  running: { Icon: CircleNotch, color: "var(--warn)" },
  pending: { Icon: CircleNotch, color: "var(--text-1)" },
  skipped: { Icon: XCircle, color: "var(--text-2)" },
};

const CONFIDENCE_COLOR = {
  high: "var(--accent)",
  medium: "var(--warn)",
  low: "var(--text-1)",
};


const InvestigationSection = ({ inv }) => {
  const [openCheck, setOpenCheck] = useState(null);
  const isDone = inv.status === "complete";
  const isFailed = inv.status === "failed";

  return (
    <div data-testid="investigation-section">
      <Overline icon={Detective}>Investigation</Overline>

      <div className="flex items-center gap-2 mb-3">
        <span className="overline" style={{ color: "var(--text-1)" }}>Status</span>
        <span
          className="font-display font-bold text-xs uppercase tracking-[0.18em]"
          style={{
            color: isDone ? "var(--accent)" : isFailed ? "var(--crit)" : "var(--warn)",
          }}
          data-testid="investigation-status"
        >
          {inv.status}
        </span>
        {inv.model_used && (
          <span className="text-[10px] font-mono ml-auto" style={{ color: "var(--text-2)" }}>
            {inv.model_used}
          </span>
        )}
      </div>

      {inv.plan_summary && (
        <div className="text-sm mb-3" style={{ color: "var(--text-1)" }}>
          <span className="overline mr-2">Plan</span>{inv.plan_summary}
        </div>
      )}

      {/* Checks ran */}
      <div className="space-y-2 mb-4" data-testid="investigation-checks">
        {(inv.checks || []).map((c) => {
          const stat = CHECK_STATUS_ICON[c.status] || CHECK_STATUS_ICON.pending;
          const open = openCheck === c.id;
          return (
            <div
              key={c.id}
              className="p-2"
              style={{ background: "var(--bg-2)", border: "1px solid var(--border)", borderRadius: 2 }}
              data-testid={`check-row-${c.check_id}`}
            >
              <button
                className="w-full flex items-center gap-3 text-left"
                onClick={() => setOpenCheck(open ? null : c.id)}
              >
                <stat.Icon size={14} weight="bold" color={stat.color} />
                <span className="font-mono text-xs">{c.check_id}</span>
                <span className="kbd">{c.runs_on}</span>
                <span className="text-xs flex-1 truncate" style={{ color: "var(--text-1)" }}>
                  {c.reason}
                </span>
                <CaretRight size={12} color="var(--text-2)" style={{ transform: open ? "rotate(90deg)" : "none", transition: "transform 200ms" }} />
              </button>
              {open && (
                <pre className="mt-2 p-2 font-mono text-[10px] scroll overflow-auto" style={{
                  background: "var(--bg-1)", border: "1px solid var(--border)", borderRadius: 2,
                  maxHeight: 220, whiteSpace: "pre-wrap",
                }}>
                  {c.error
                    ? `ERROR: ${c.error}`
                    : JSON.stringify(c.result, null, 2) || "(no output yet)"}
                </pre>
              )}
            </div>
          );
        })}
      </div>

      {isFailed && inv.error && (
        <div className="text-xs sev-error mb-3">{inv.error}</div>
      )}

      {isDone && (
        <div className="space-y-4">
          <UrgencyBadge urgency={inv.urgency} reason={inv.urgency_reason} />
          <div>
            <div className="overline mb-1 flex items-center gap-2">
              Root Cause
              <span
                className="font-display font-bold uppercase tracking-[0.18em]"
                style={{ color: CONFIDENCE_COLOR[inv.confidence] || "var(--text-1)", fontSize: 10 }}
                data-testid="investigation-confidence"
              >
                {inv.confidence} confidence
              </span>
            </div>
            <div className="text-sm" data-testid="investigation-root-cause">{inv.root_cause}</div>
          </div>

          {inv.affected_component && (
            <div>
              <div className="overline mb-1">Affected Component</div>
              <div className="text-sm font-mono">{inv.affected_component}</div>
            </div>
          )}

          {(inv.evidence || []).length > 0 && (
            <div>
              <div className="overline mb-1">Evidence</div>
              <ul className="space-y-1.5">
                {inv.evidence.map((e, i) => (
                  <li key={i} className="text-xs">
                    <span className="font-mono sev-success">{e.check}</span>
                    <span style={{ color: "var(--text-1)" }}> · {e.finding}</span>
                  </li>
                ))}
              </ul>
            </div>
          )}

          {(inv.recommended_actions || []).length > 0 && (
            <div>
              <div className="overline mb-1">Recommended Manual Steps</div>
              <p className="text-[10px] mb-1" style={{ color: "var(--text-2)" }}>
                The investigation agent is read-only. You perform these steps.
              </p>
              <ol className="space-y-2 mt-1">
                {inv.recommended_actions.map((a, i) => (
                  <li key={i} className="flex gap-3 text-sm">
                    <span className="font-mono sev-success">{String(i + 1).padStart(2, "0")}</span>
                    <span>{a}</span>
                  </li>
                ))}
              </ol>
            </div>
          )}
        </div>
      )}
    </div>
  );
};

/* -------------------------------------------------------------------------- */
/* Optimize                                                                   */
/* -------------------------------------------------------------------------- */
const OptimizeView = () => {
  const [focus, setFocus] = useState("all");
  const [data, setData] = useState(null);
  const [loading, setLoading] = useState(false);
  const [err, setErr] = useState(null);

  const run = async () => {
    setLoading(true);
    setErr(null);
    setData(null);
    try {
      const r = await api.post("/optimize/recommend", { provider: "anthropic", focus });
      setData(r.data);
    } catch (e) {
      setErr(e?.response?.data?.detail || e.message);
    } finally {
      setLoading(false);
    }
  };

  return (
    <div className="grid grid-cols-1 lg:grid-cols-5 gap-4 lg:gap-6">
      <div className="lg:col-span-2 card p-5">
        <Overline icon={Wrench}>AI Optimization Engine</Overline>
        <p className="text-sm mt-1" style={{ color: "var(--text-1)" }}>
          The AI inspects your latest system snapshot and produces safe tuning
          recommendations across disk cleanup, startup programs, services,
          memory/CPU hogs, and general performance.
        </p>

        <div className="mt-5 space-y-3">
          <div>
            <div className="overline mb-1">Focus Area</div>
            <select data-testid="optimize-focus-select" className="select w-full" value={focus} onChange={(e) => setFocus(e.target.value)}>
              <option value="all">Everything</option>
              <option value="disk">Disk cleanup</option>
              <option value="startup">Startup programs</option>
              <option value="services">Windows services</option>
              <option value="memory">Memory & CPU hogs</option>
            </select>
          </div>
          <button data-testid="optimize-run-btn" className="btn w-full justify-center" onClick={run} disabled={loading}>
            <Lightning size={14} />
            {loading ? "Analyzing…" : "Generate Recommendations"}
          </button>
        </div>

        {err && <div className="mt-4 text-xs sev-error">{err}</div>}
      </div>

      <div className="lg:col-span-3 card p-5" data-testid="optimize-results">
        <Overline icon={ListChecks}>Recommendations</Overline>
        {!data && !loading && (
          <div className="py-10 text-center text-sm" style={{ color: "var(--text-2)" }}>
            Run the optimizer to see AI-curated safe tweaks for your system.
          </div>
        )}
        {loading && (
          <div className="py-12 text-center scan-line" style={{ minHeight: 220 }}>
            <Sparkle size={28} weight="duotone" color="var(--accent)" />
            <div className="overline mt-3">Analyzing system…</div>
          </div>
        )}
        {data && (
          <div>
            <div className="text-sm" style={{ color: "var(--text-0)" }}>{data.summary}</div>
            <div className="text-[10px] font-mono mt-1" style={{ color: "var(--text-2)" }}>
              {data.model_used} · {new Date(data.generated_at).toLocaleString()}
            </div>
            <div className="mt-5 space-y-5 scroll overflow-auto pr-2" style={{ maxHeight: "60vh" }}>
              {(data.categories || []).map((cat, i) => (
                <div key={i}>
                  <div className="font-display font-bold uppercase text-sm tracking-[0.18em] sev-success">
                    {cat.name}
                  </div>
                  <ul className="mt-2 space-y-2">
                    {(cat.recommendations || []).map((r, j) => (
                      <li key={j} className="p-3" style={{ background: "var(--bg-2)", border: "1px solid var(--border)", borderRadius: 2 }}>
                        <div className="flex items-center justify-between gap-2">
                          <div className="font-display font-bold text-sm">{r.title}</div>
                          <div className="flex items-center gap-2">
                            <RiskPill risk={r.risk} />
                            {r.estimated_gain && (
                              <span className="overline sev-success">{r.estimated_gain}</span>
                            )}
                          </div>
                        </div>
                        <div className="text-xs mt-1" style={{ color: "var(--text-1)" }}>{r.why}</div>
                        <div className="text-xs mt-2 font-mono" style={{ color: "var(--text-0)" }}>{r.how}</div>
                      </li>
                    ))}
                  </ul>
                </div>
              ))}
            </div>
          </div>
        )}
      </div>
    </div>
  );
};

const RiskPill = ({ risk }) => {
  const r = (risk || "low").toLowerCase();
  const map = { low: "info", medium: "warning", high: "critical" };
  return <SeverityPill severity={map[r] || "info"} />;
};

/* -------------------------------------------------------------------------- */
/* Specs Advisor                                                              */
/* -------------------------------------------------------------------------- */
const SpecAdvisor = () => {
  const [name, setName] = useState("");
  const [type, setType] = useState("game");
  const [notes, setNotes] = useState("");
  const [data, setData] = useState(null);
  const [loading, setLoading] = useState(false);
  const [err, setErr] = useState(null);

  const run = async () => {
    if (!name.trim()) return;
    setLoading(true); setErr(null); setData(null);
    try {
      const r = await api.post("/specs/advisor", {
        provider: "anthropic", program_name: name, program_type: type, notes,
      });
      setData(r.data);
    } catch (e) {
      setErr(e?.response?.data?.detail || e.message);
    } finally { setLoading(false); }
  };

  const verdictColor = {
    can_run_great: "var(--accent)",
    can_run_well: "#9DEEC1",
    can_run_with_tweaks: "var(--warn)",
    not_recommended: "var(--crit)",
  }[data?.verdict] || "var(--text-1)";

  return (
    <div className="grid grid-cols-1 lg:grid-cols-5 gap-4 lg:gap-6">
      <div className="lg:col-span-2 card p-5">
        <Overline icon={GameController}>Game & Program Spec Advisor</Overline>
        <p className="text-sm mt-1" style={{ color: "var(--text-1)" }}>
          Tell SysSentry what you want to run. The AI compares it to your hardware and
          recommends safe settings.
        </p>
        <div className="mt-5 space-y-3">
          <div>
            <div className="overline mb-1">Program / Game</div>
            <input data-testid="specs-name-input" className="input w-full" placeholder="e.g. Cyberpunk 2077, Blender, DaVinci Resolve" value={name} onChange={(e) => setName(e.target.value)} />
          </div>
          <div>
            <div className="overline mb-1">Type</div>
            <select data-testid="specs-type-select" className="select w-full" value={type} onChange={(e) => setType(e.target.value)}>
              <option value="game">Game</option>
              <option value="app">Application</option>
            </select>
          </div>
          <div>
            <div className="overline mb-1">Notes (optional)</div>
            <textarea data-testid="specs-notes-input" className="input w-full" rows={3} placeholder="e.g. competitive multiplayer, prefer 120 fps over visuals" value={notes} onChange={(e) => setNotes(e.target.value)} />
          </div>
          <button data-testid="specs-run-btn" className="btn w-full justify-center" disabled={loading || !name.trim()} onClick={run}>
            <Lightning size={14} /> {loading ? "Analyzing…" : "Get Recommended Settings"}
          </button>
          {err && <div className="text-xs sev-error">{err}</div>}
        </div>
      </div>

      <div className="lg:col-span-3 card p-5" data-testid="specs-results">
        <Overline icon={MonitorPlay}>Verdict</Overline>
        {!data && !loading && (
          <div className="py-10 text-center text-sm" style={{ color: "var(--text-2)" }}>
            Enter a program and hit <span className="kbd">Get Recommended Settings</span>.
          </div>
        )}
        {loading && (
          <div className="py-12 text-center scan-line" style={{ minHeight: 220 }}>
            <Sparkle size={28} weight="duotone" color="var(--accent)" />
            <div className="overline mt-3">Analyzing compatibility…</div>
          </div>
        )}
        {data && (
          <div className="scroll overflow-auto pr-2" style={{ maxHeight: "62vh" }}>
            <div className="flex items-center justify-between gap-2">
              <div className="font-display font-black text-2xl">{data.program_name}</div>
              <div className="font-display font-bold uppercase tracking-[0.18em]" style={{ color: verdictColor }}>
                {(data.verdict || "—").replaceAll("_", " ")}
              </div>
            </div>
            <div className="text-sm mt-2" style={{ color: "var(--text-1)" }}>{data.summary}</div>

            {data.recommended_settings && (
              <div className="mt-5 grid grid-cols-2 md:grid-cols-4 gap-3">
                <SettingTile label="Resolution" value={data.recommended_settings.resolution} />
                <SettingTile label="Preset" value={data.recommended_settings.preset} />
                <SettingTile label="FPS Target" value={data.recommended_settings.framerate_target} />
                <SettingTile label="Notes" value={data.recommended_settings.notes} />
              </div>
            )}

            {data.per_setting?.length > 0 && (
              <div className="mt-5">
                <div className="overline mb-2">Per-setting tuning</div>
                <ul className="space-y-2">
                  {data.per_setting.map((s, i) => (
                    <li key={i} className="p-3" style={{ background: "var(--bg-2)", border: "1px solid var(--border)", borderRadius: 2 }}>
                      <div className="flex justify-between gap-2">
                        <span className="font-display font-bold text-sm">{s.name}</span>
                        <span className="font-mono text-sm sev-success">{s.value}</span>
                      </div>
                      <div className="text-xs mt-1" style={{ color: "var(--text-1)" }}>{s.reason}</div>
                    </li>
                  ))}
                </ul>
              </div>
            )}

            {data.bottlenecks?.length > 0 && (
              <div className="mt-5">
                <div className="overline mb-2 sev-warning">Bottlenecks</div>
                <ul className="space-y-1 text-sm">
                  {data.bottlenecks.map((b, i) => <li key={i}>· {b}</li>)}
                </ul>
              </div>
            )}

            {data.upgrade_suggestions?.length > 0 && (
              <div className="mt-5">
                <div className="overline mb-2">Upgrade ideas</div>
                <ul className="space-y-1 text-sm">
                  {data.upgrade_suggestions.map((u, i) => <li key={i} style={{ color: "var(--text-1)" }}>· {u}</li>)}
                </ul>
              </div>
            )}

            <div className="text-[10px] font-mono mt-5" style={{ color: "var(--text-2)" }}>
              {data.model_used} · {new Date(data.generated_at).toLocaleString()}
            </div>
          </div>
        )}
      </div>
    </div>
  );
};

const SettingTile = ({ label, value }) => (
  <div className="p-3" style={{ background: "var(--bg-2)", border: "1px solid var(--border)", borderRadius: 2 }}>
    <div className="overline">{label}</div>
    <div className="mt-1 font-display font-bold text-sm">{value || "—"}</div>
  </div>
);

/* -------------------------------------------------------------------------- */
/* Helper Agent setup                                                         */
/* -------------------------------------------------------------------------- */
const AgentSetup = ({ agent, refresh }) => {
  return (
    <div className="grid grid-cols-1 lg:grid-cols-5 gap-4 lg:gap-6">
      <div className="lg:col-span-3 card p-5">
        <Overline icon={Plug}>Connect Your Windows PC</Overline>
        <p className="text-sm mt-1" style={{ color: "var(--text-1)" }}>
          SysSentry reads your Event Logs through the official <span className="kbd">win32evtlog</span> Windows API.
          A tiny Python script runs on your PC, polls new events every 30 seconds, and posts them here. Nothing
          is read from your files — only event-log metadata + system metrics.
        </p>

        <div className="mt-5">
          <div className="overline mb-1">1 · Install requirements</div>
          <pre className="font-mono text-xs p-3 scroll overflow-auto" style={{ background: "var(--bg-2)", border: "1px solid var(--border)", borderRadius: 2 }}>
{`pip install pywin32 psutil wmi requests`}
          </pre>
        </div>

        <div className="mt-4">
          <div className="overline mb-1">2 · Point the agent at this backend</div>
          <pre className="font-mono text-xs p-3 scroll overflow-auto" style={{ background: "var(--bg-2)", border: "1px solid var(--border)", borderRadius: 2 }}>
{`$env:SYSSENTRY_URL = "${BACKEND_URL}"
python syssentry_agent.py`}
          </pre>
        </div>

        <div className="mt-4">
          <div className="overline mb-1">3 · Confirm connection</div>
          <p className="text-sm" style={{ color: "var(--text-1)" }}>
            The header pill will turn green once a heartbeat arrives. New events appear in the
            <span className="kbd"> Event Logs </span> tab in real time.
          </p>
        </div>

        <div className="mt-5 flex flex-wrap items-center gap-3">
          <a
            data-testid="download-agent-script"
            className="btn"
            href={`${API}/helper-agent/download`}
          >
            <Terminal size={14} /> Download syssentry_agent.py
          </a>
          <a
            data-testid="view-agent-source"
            className="btn secondary"
            href={`${API}/helper-agent/source`}
            target="_blank"
            rel="noopener noreferrer"
          >
            <Eye size={14} /> View source
          </a>
          <a
            data-testid="view-agent-readme"
            className="btn secondary"
            href={`${API}/helper-agent/readme`}
            target="_blank"
            rel="noopener noreferrer"
          >
            <ListChecks size={14} /> README
          </a>
          <button className="btn ghost" data-testid="agent-refresh-btn" onClick={refresh}>
            <ArrowsClockwise size={14} /> Refresh Status
          </button>
        </div>
      </div>

      <div className="lg:col-span-2 card p-5">
        <Overline icon={PlugsConnected}>Connection</Overline>
        <div className="flex items-center gap-3 mt-2">
          <span className={`pulse-dot ${agent?.connected ? "" : "off"}`} />
          <span className="font-display font-bold text-lg" style={{ color: agent?.connected ? "var(--accent)" : "var(--text-1)" }}>
            {agent?.connected ? "ONLINE" : "OFFLINE"}
          </span>
        </div>
        <div className="mt-4 space-y-2 text-xs font-mono">
          <Row label="HOSTNAME" value={agent?.hostname || "—"} />
          <Row label="OS" value={agent?.os_version || "—"} />
          <Row label="LAST SEEN" value={agent?.last_seen ? new Date(agent.last_seen).toLocaleString() : "—"} />
          <Row label="DELAY" value={agent?.seconds_since_last_seen != null ? `${agent.seconds_since_last_seen.toFixed(0)}s` : "—"} />
        </div>
        <div className="divider-h my-4" />
        <Overline icon={ShieldCheck}>Privacy</Overline>
        <ul className="text-xs space-y-1" style={{ color: "var(--text-1)" }}>
          <li>· Event log metadata + system metrics only.</li>
          <li>· No file contents are uploaded.</li>
          <li>· Stop anytime: just close the script.</li>
        </ul>
      </div>
    </div>
  );
};

const Row = ({ label, value }) => (
  <div className="flex justify-between gap-2">
    <span style={{ color: "var(--text-2)" }}>{label}</span>
    <span className="text-right truncate max-w-[60%]" title={value}>{value}</span>
  </div>
);

/* -------------------------------------------------------------------------- */
/* Hardware Health (Tier 2)                                                   */
/* -------------------------------------------------------------------------- */
const COMPONENT_META = {
  cpu:     { label: "CPU",          Icon: Cpu },
  memory:  { label: "Memory",       Icon: Memory },
  storage: { label: "Storage",      Icon: HardDrives },
  gpu:     { label: "GPU",          Icon: MonitorPlay },
  network: { label: "Network",      Icon: Network },
  battery: { label: "Battery",      Icon: BatteryHigh },
};

const STATUS_COLOR = {
  green: "var(--accent)",
  amber: "var(--warn)",
  red: "var(--crit)",
  unknown: "var(--text-1)",
};

const STATUS_BG = {
  green: "rgba(0,255,102,0.08)",
  amber: "rgba(255,159,10,0.10)",
  red: "rgba(255,59,48,0.12)",
  unknown: "rgba(255,255,255,0.04)",
};

const HardwareCard = ({ name, card }) => {
  const meta = COMPONENT_META[name] || { label: name, Icon: ShieldCheck };
  const Icon = meta.Icon;
  const status = card?.status || "unknown";
  const color = STATUS_COLOR[status];
  const [open, setOpen] = useState(false);
  return (
    <div
      data-testid={`hw-card-${name}`}
      className="card-flat p-4"
      style={{ background: STATUS_BG[status], borderColor: status === "unknown" ? "var(--border)" : color }}
    >
      <div className="flex items-start justify-between gap-3">
        <div className="flex items-center gap-3 min-w-0">
          <Icon size={20} weight="duotone" color={color} />
          <div className="min-w-0">
            <div className="overline">{meta.label}</div>
            <div
              className="font-display font-black text-sm uppercase tracking-[0.18em]"
              style={{ color }}
              data-testid={`hw-status-${name}`}
            >
              {status}
            </div>
          </div>
        </div>
        <button className="btn ghost" onClick={() => setOpen(!open)} data-testid={`hw-toggle-${name}`}>
          <CaretRight size={12} style={{ transform: open ? "rotate(90deg)" : "none", transition: "transform 200ms" }} />
        </button>
      </div>
      <p className="text-sm mt-3" style={{ color: "var(--text-0)" }}>{card?.note}</p>
      {open && (
        <div className="mt-3 space-y-2">
          {(card?.evidence || []).length > 0 && (
            <ul className="text-xs space-y-1 font-mono" style={{ color: "var(--text-1)" }}>
              {card.evidence.map((e, i) => <li key={i}>· {e}</li>)}
            </ul>
          )}
          {card?.result && (
            <pre className="p-2 font-mono text-[10px] scroll overflow-auto" style={{
              background: "var(--bg-2)", border: "1px solid var(--border)", borderRadius: 2,
              maxHeight: 220, whiteSpace: "pre-wrap",
            }}>
              {JSON.stringify(card.result, null, 2)}
            </pre>
          )}
        </div>
      )}
    </div>
  );
};

const HardwareView = ({ agent }) => {
  const [scan, setScan] = useState(null);
  const [loading, setLoading] = useState(false);
  const [err, setErr] = useState(null);
  const [polling, setPolling] = useState(false);

  const loadLatest = useCallback(async () => {
    try {
      const r = await api.get("/hardware/scan/latest");
      setScan(r.data || null);
    } catch (e) {
      console.error(e);
    }
  }, []);

  useEffect(() => {
    let cancelled = false;
    const t1 = setTimeout(() => { if (!cancelled) loadLatest(); }, 0);
    return () => { cancelled = true; clearTimeout(t1); };
  }, [loadLatest]);

  // Poll while a scan is running.
  useEffect(() => {
    if (!scan || scan.status === "complete" || scan.status === "failed") return undefined;
    let cancelled = false;
    const startPoll = setTimeout(() => { if (!cancelled) setPolling(true); }, 0);
    const tick = async () => {
      if (cancelled) return;
      try {
        const r = await api.get(`/hardware/scan/${scan.id}`);
        if (!cancelled) {
          setScan(r.data);
          if (r.data.status === "complete" || r.data.status === "failed") {
            setPolling(false);
          }
        }
      } catch (e) {
        console.error(e);
      }
    };
    const t = setInterval(tick, 3000);
    return () => { cancelled = true; clearTimeout(startPoll); clearInterval(t); };
  }, [scan]);

  const startScan = async () => {
    setLoading(true); setErr(null);
    try {
      const r = await api.post("/hardware/scan", {});
      setScan(r.data);
    } catch (e) {
      setErr(e?.response?.data?.detail || e.message);
    } finally {
      setLoading(false);
    }
  };

  const elevated = scan?.elevated_at_start ?? agent?.elevated;
  const components = scan?.components || {};
  const progress = scan
    ? `${scan.checks.filter((c) => c.status === "done" || c.status === "failed").length}/${scan.checks.length}`
    : "0/0";

  return (
    <div className="space-y-6">
      <div className="card p-5 scan-line" data-testid="hardware-header">
        <Overline icon={Heartbeat}>Hardware Health · Read-only triage</Overline>
        <div className="flex flex-wrap items-start gap-4 mt-2">
          <div className="flex-1 min-w-[280px]">
            <p className="text-sm" style={{ color: "var(--text-1)" }}>
              Tier 2 reads genuine hardware signals — WHEA CPU/memory/PCIe errors, thermal throttling,
              SMART counters, GPU temperatures and driver timeouts, NIC resets, battery wear — under
              your real workload. Clean over time = strong evidence the hardware itself is healthy.
              This is observation only; any recommended action is a manual step you decide on.
            </p>
            <div className="flex flex-wrap items-center gap-2 mt-3 text-[11px]">
              {agent?.connected ? (
                <span className="kbd sev-success" style={{ borderColor: "var(--accent)" }}>HELPER AGENT ONLINE</span>
              ) : (
                <span className="kbd sev-warning">HELPER AGENT OFFLINE</span>
              )}
              <span className="kbd">
                {elevated === true ? "ELEVATED" : elevated === false ? "NOT ELEVATED" : "ELEVATION UNKNOWN"}
              </span>
              {agent?.is_laptop && <span className="kbd">LAPTOP</span>}
            </div>
            {elevated === false && (
              <p className="text-[11px] mt-2 sev-warning">
                Some hardware checks (SMART reliability counters, certain event logs) return richer
                data when the helper agent is launched as Administrator. The scan still runs, just
                with limited fields.
              </p>
            )}
          </div>
          <div className="flex flex-col items-end gap-2">
            <button
              data-testid="hardware-scan-btn"
              className="btn"
              onClick={startScan}
              disabled={loading || !agent?.connected || polling}
              title={agent?.connected ? "" : "Helper agent must be online to run hardware checks."}
            >
              <Lightning size={14} /> {polling ? "Scanning…" : loading ? "Queuing…" : scan ? "Re-run scan" : "Run hardware scan"}
            </button>
            {scan && (
              <div className="text-[10px] font-mono" style={{ color: "var(--text-2)" }}>
                {scan.status.toUpperCase()} · {progress} checks · {new Date(scan.created_at).toLocaleString()}
              </div>
            )}
          </div>
        </div>
        {err && <div className="mt-3 text-xs sev-error">{err}</div>}
      </div>

      {!scan && (
        <div className="card p-8 text-center" data-testid="hardware-empty">
          <ShieldCheck size={28} weight="duotone" color="var(--accent)" />
          <p className="mt-3 text-sm" style={{ color: "var(--text-1)" }}>
            No scans yet. Click <span className="kbd">Run hardware scan</span> to queue the read-only
            check battery on your machine.
          </p>
        </div>
      )}

      {scan && (
        <>
          <div className="grid grid-cols-1 md:grid-cols-2 xl:grid-cols-3 gap-4" data-testid="hardware-grid">
            {Object.entries(components).map(([k, card]) => (
              <HardwareCard key={k} name={k} card={card} />
            ))}
            {Object.keys(components).length === 0 && (
              <div className="text-sm" style={{ color: "var(--text-2)" }}>
                Checks in progress… {progress}
              </div>
            )}
          </div>

          <div className="card p-5" data-testid="hardware-checks-detail">
            <Overline icon={ListChecks}>Underlying checks</Overline>
            <div className="space-y-2 mt-2">
              {scan.checks.map((c) => {
                const stat = CHECK_STATUS_ICON[c.status] || CHECK_STATUS_ICON.pending;
                return (
                  <div key={c.id} className="flex items-center gap-3 text-xs font-mono p-2"
                       style={{ background: "var(--bg-2)", border: "1px solid var(--border)", borderRadius: 2 }}>
                    <stat.Icon size={14} weight="bold" color={stat.color} />
                    <span className="w-44">{c.check_id}</span>
                    <span className="kbd">{c.runs_on}</span>
                    <span style={{ color: "var(--text-1)" }}>{c.status}</span>
                    {c.error && <span className="sev-error truncate flex-1">· {c.error}</span>}
                  </div>
                );
              })}
            </div>
          </div>
        </>
      )}
    </div>
  );
};


/* -------------------------------------------------------------------------- */
/* Main App                                                                   */
/* -------------------------------------------------------------------------- */
function App() {
  const [active, setActive] = useState("overview");
  const [agent, setAgent] = useState(null);
  const [metrics, setMetrics] = useState(null);
  const [score, setScore] = useState(null);
  const [events, setEvents] = useState([]);
  const [diagnosing, setDiagnosing] = useState(null);
  const [investigating, setInvestigating] = useState(null);
  // Stores a pending severity filter handed to EventsView when the user clicks
  // a 24h tile on the Overview.
  const [pendingEventsSeverity, setPendingEventsSeverity] = useState(null);

  const fetchAll = useCallback(async () => {
    try {
      const [a, m, s, e] = await Promise.all([
        api.get("/agent/status"),
        api.get("/system/metrics"),
        api.get("/system/score"),
        // Fetch everything (benign included) — EventsView hides benign rows
        // client-side by default so it can show the "Show benign (N)" count.
        api.get("/events", { params: { limit: 200, include_benign: true } }),
      ]);
      setAgent(a.data);
      setMetrics(m.data || null);
      setScore(s.data);
      setEvents(e.data || []);
    } catch (e) {
      console.error("Failed to fetch", e);
    }
  }, []);

  useEffect(() => {
    let cancelled = false;
    const run = () => {
      if (cancelled) return;
      fetchAll();
    };
    const id = setTimeout(run, 0);
    const t = setInterval(run, 15000);
    return () => {
      cancelled = true;
      clearTimeout(id);
      clearInterval(t);
    };
  }, [fetchAll]);

  const seedDemo = async () => {
    try {
      await api.post("/seed/demo");
      fetchAll();
    } catch (e) {
      console.error(e);
    }
  };

  const eventsSummary = useMemo(() => {
    const s = { critical: 0, error: 0, warning: 0, info: 0 };
    const dayAgoMs = 24 * 60 * 60 * 1000;
    let latest = 0;
    for (const e of events) {
      const t = new Date(e.time_created).getTime();
      if (t > latest) latest = t;
    }
    const threshold = latest - dayAgoMs;
    for (const e of events) {
      const t = new Date(e.time_created).getTime();
      if (t >= threshold && s[e.severity_bucket] != null) {
        s[e.severity_bucket] += 1;
      }
    }
    return s;
  }, [events]);

  const handleDiagnose = async (eventId) => {
    setDiagnosing(eventId);
    try {
      const r = await api.post(`/events/${eventId}/diagnose`, { provider: "anthropic" });
      setEvents((prev) => prev.map((e) => (e.id === eventId ? r.data : e)));
    } catch (e) {
      console.error(e);
      alert(`Diagnosis failed: ${e?.response?.data?.detail || e.message}`);
    } finally {
      setDiagnosing(null);
    }
  };

  const handleInvestigate = async (eventId) => {
    setInvestigating(eventId);
    try {
      const r = await api.post(`/events/${eventId}/investigate`, { provider: "anthropic" });
      let inv = r.data;
      setEvents((prev) =>
        prev.map((e) => (e.id === eventId ? { ...e, investigation: inv } : e))
      );
      const deadline = Date.now() + 120000;
      while (inv && inv.status !== "complete" && inv.status !== "failed" && Date.now() < deadline) {
        await new Promise((res) => setTimeout(res, 2500));
        const pr = await api.get(`/events/${eventId}/investigation`);
        inv = pr.data;
        if (inv) {
          setEvents((prev) =>
            prev.map((e) => (e.id === eventId ? { ...e, investigation: inv } : e))
          );
        }
      }
    } catch (e) {
      console.error(e);
      alert(`Investigation failed: ${e?.response?.data?.detail || e.message}`);
    } finally {
      setInvestigating(null);
      fetchAll();
    }
  };

  const handleJump = (target, opts) => {
    if (opts?.severity) setPendingEventsSeverity(opts.severity);
    setActive(target);
  };

  return (
    <div className="min-h-screen flex flex-col">
      <Header
        agent={agent}
        score={score?.score}
        onRefresh={fetchAll}
        onSeed={seedDemo}
      />
      <div className="flex flex-1">
        <Sidebar active={active} setActive={setActive} />
        <main className="flex-1 p-4 md:p-6 scroll overflow-auto" data-testid="main-content">
          {active === "overview" && (
            <Overview
              metrics={metrics}
              scoreData={score}
              eventsSummary={eventsSummary}
              onJump={handleJump}
            />
          )}
          {active === "events" && (
            <EventsView
              events={events}
              refresh={fetchAll}
              onDiagnose={handleDiagnose}
              diagnosing={diagnosing}
              onInvestigate={handleInvestigate}
              investigating={investigating}
              agentConnected={!!agent?.connected}
              initialSeverity={pendingEventsSeverity}
              onConsumedInitialSeverity={() => setPendingEventsSeverity(null)}
            />
          )}
          {active === "optimize" && (
            <OptimizeView />
          )}
          {active === "specs" && (
            <SpecAdvisor />
          )}
          {active === "hardware" && (
            <HardwareView agent={agent} />
          )}
          {active === "agent" && <AgentSetup agent={agent} refresh={fetchAll} />}
        </main>
      </div>
    </div>
  );
}

export default App;
