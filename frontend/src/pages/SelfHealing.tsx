import React, { useCallback, useEffect, useState } from 'react';
import { api, live, API_BASE_URL } from '../services/api';
import { HealingSession, Incident, IncidentSuggestions } from '../types';
import { LiveHealingSimulator } from '../components/healing/LiveHealingSimulator';
import { HealingPipeline } from '../components/healing/HealingPipeline';
import { LoadingState } from '../components/ui/LoadingState';
import { EmptyState } from '../components/ui/EmptyState';
import { Card } from '../components/ui/Card';
import { Badge } from '../components/ui/Badge';
import { Button } from '../components/ui/Button';
import { cn } from '../lib/utils';
import { Sparkles, ShieldCheck, WifiOff, Wand2, Copy, Check, RefreshCw, Clock } from 'lucide-react';

const OPEN_STATUSES = ['open', 'investigating', 'healing', 'validating'];

function severityVariant(severity: string): 'danger' | 'warning' | 'info' {
  return severity === 'critical' ? 'danger' : severity === 'warning' ? 'warning' : 'info';
}

const CopyButton: React.FC<{ text: string }> = ({ text }) => {
  const [copied, setCopied] = useState(false);
  return (
    <button
      type="button"
      aria-label="Copy"
      className="text-slate-500 hover:text-cyan-300 transition-colors"
      onClick={() => {
        navigator.clipboard?.writeText(text).then(() => {
          setCopied(true);
          setTimeout(() => setCopied(false), 1500);
        });
      }}
    >
      {copied ? <Check className="w-3.5 h-3.5 text-emerald-400" /> : <Copy className="w-3.5 h-3.5" />}
    </button>
  );
};

const Suggestions: React.FC<{ incident: Incident }> = ({ incident }) => {
  const [data, setData] = useState<IncidentSuggestions | null>(null);
  const [failed, setFailed] = useState(false);

  useEffect(() => {
    setData(null);
    setFailed(false);
    live.suggestions(incident.id).then(setData).catch(() => setFailed(true));
  }, [incident.id]);

  const healCommand = `curl -X POST ${API_BASE_URL}/api/incidents/${incident.id}/heal -H 'Content-Type: application/json' -H "X-ScrapeGuard-Key: $SCRAPEGUARD_API_KEY" -d '{}'`;

  return (
    <div className="space-y-4">
      <h3 className="text-sm font-semibold text-white flex items-center gap-2">
        <Wand2 className="w-4 h-4 text-purple-400" /> Suggested fixes
      </h3>
      {failed && <p className="text-xs text-rose-300 font-mono">Could not load suggestions.</p>}
      {!data && !failed && <p className="text-xs text-slate-500 font-mono">Looking for where the data moved…</p>}
      {data && data.suggestions.length > 0 && (
        <div className="overflow-x-auto">
          <table className="w-full text-xs font-mono">
            <thead>
              <tr className="text-slate-500 text-left border-b border-slate-800">
                <th className="py-2 pr-3 font-medium">Field</th>
                <th className="py-2 pr-3 font-medium">New selector</th>
                <th className="py-2 pr-3 font-medium">Confidence</th>
                <th className="py-2 font-medium">Matched from last good run</th>
              </tr>
            </thead>
            <tbody>
              {data.suggestions.map((s) => (
                <tr key={s.field} className="border-b border-slate-800/60 align-top">
                  <td className="py-2.5 pr-3 text-slate-200">{s.field}</td>
                  <td className="py-2.5 pr-3">
                    <span className="inline-flex items-center gap-2 text-cyan-300 bg-slate-950/70 border border-slate-800 rounded px-2 py-1">
                      {s.selector}
                      <CopyButton text={s.selector} />
                    </span>
                  </td>
                  <td className="py-2.5 pr-3">
                    <Badge variant={s.confidence === 'high' ? 'success' : s.confidence === 'medium' ? 'warning' : 'default'}>{s.confidence}</Badge>
                  </td>
                  <td className="py-2.5 text-slate-400">
                    {s.elements_matching_known_values}/{s.elements_with_selector} elements · e.g. {s.examples.join(', ')}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
      {data && data.unresolved.length > 0 && (
        <p className="text-xs text-amber-300 font-mono">No confident suggestion for: {data.unresolved.join(', ')}.</p>
      )}
      {data && <p className="text-[11px] text-slate-500 font-mono">{data.note}</p>}

      {incident.collectorId && incident.collectorId !== 'pending' && OPEN_STATUSES.includes(incident.status) && (
        <div className="rounded-lg border border-slate-800 bg-slate-950/50 p-3 space-y-2">
          <p className="text-xs text-slate-300">
            This is a Bright Data collector (<span className="font-mono text-cyan-300">{incident.collectorId}</span>). You can also ask Bright Data's AI to heal it:
          </p>
          <div className="flex items-start gap-2">
            <code className="flex-1 text-[11px] text-slate-400 break-all">{healCommand}</code>
            <CopyButton text={healCommand} />
          </div>
        </div>
      )}
    </div>
  );
};

const IncidentDetail: React.FC<{ incident: Incident }> = ({ incident }) => {
  const resolved = incident.status === 'resolved';
  return (
    <Card className="space-y-6">
      <div className="flex flex-wrap items-start justify-between gap-3">
        <div className="space-y-1">
          <div className="flex items-center gap-2 flex-wrap">
            <Badge variant={severityVariant(incident.severity)} dot>{incident.severity}</Badge>
            <Badge variant={resolved ? 'success' : 'outline'}>{incident.recoveryStatus}</Badge>
            <span className="text-[11px] text-slate-500 font-mono">{incident.id}</span>
          </div>
          <h2 className="text-lg font-semibold text-white">{incident.title}</h2>
          <p className="text-xs text-slate-400 font-mono">
            {incident.source} · detected {incident.timeAgo} · {incident.recordsAffected} records
          </p>
        </div>
        <div className="flex gap-4 text-center font-mono">
          {[
            ['Before', incident.healthBefore],
            ['During', incident.healthDuring],
            ['After', incident.healthAfter],
          ].map(([label, value]) => (
            <div key={label as string}>
              <div className="text-[10px] uppercase tracking-wider text-slate-500">{label}</div>
              <div className={cn('text-lg', Number(value) >= 90 ? 'text-emerald-400' : 'text-amber-300')}>{Number(value).toFixed(0)}</div>
            </div>
          ))}
        </div>
      </div>

      <div className="rounded-lg border border-rose-500/20 bg-rose-500/5 p-3">
        <div className="text-[10px] uppercase tracking-wider text-rose-300/80 mb-1">Diagnosis</div>
        <p className="text-sm text-slate-200">{incident.rootCause}</p>
        {incident.affectedFields.length > 0 && (
          <div className="flex gap-1.5 mt-2 flex-wrap">
            {incident.affectedFields.map((f) => (
              <Badge key={f} variant="danger">{f}</Badge>
            ))}
          </div>
        )}
      </div>

      {!resolved && <Suggestions incident={incident} />}
      {resolved && <p className="text-sm text-emerald-300">{incident.repairSummary}</p>}

      <div className="space-y-3">
        <h3 className="text-sm font-semibold text-white flex items-center gap-2">
          <Clock className="w-4 h-4 text-cyan-400" /> Timeline
        </h3>
        <ol className="space-y-2 border-l border-slate-800 ml-1.5">
          {incident.timeline.map((event) => (
            <li key={event.id} className="pl-4 relative">
              <span className={cn('absolute -left-[5px] top-1.5 w-2.5 h-2.5 rounded-full', event.stage === 'recover' ? 'bg-emerald-400' : event.stage === 'detect' ? 'bg-rose-400' : 'bg-cyan-400')} />
              <div className="text-[11px] text-slate-500 font-mono">{event.timeFormatted}</div>
              <div className="text-xs text-slate-300">{event.description || event.title}</div>
            </li>
          ))}
        </ol>
      </div>
    </Card>
  );
};

export const SelfHealing: React.FC = () => {
  const [incidents, setIncidents] = useState<Incident[] | null>(null);
  const [offline, setOffline] = useState(false);
  const [selectedId, setSelectedId] = useState<string | null>(null);
  const [demo, setDemo] = useState<HealingSession | null>(null);

  const load = useCallback(() => {
    live
      .incidents()
      .then((rows) => {
        const sorted = [...rows].sort((a, b) => Number(OPEN_STATUSES.includes(b.status)) - Number(OPEN_STATUSES.includes(a.status)));
        setIncidents(sorted);
        setOffline(false);
        setSelectedId((current) => current ?? sorted[0]?.id ?? null);
      })
      .catch(() => {
        setOffline(true);
        setIncidents([]);
        api.getHealingStatus('heal-0042').then(setDemo);
      });
  }, []);

  useEffect(load, [load]);

  if (incidents === null) return <LoadingState label="Loading incidents..." />;

  const selected = incidents.find((i) => i.id === selectedId) ?? null;
  const openCount = incidents.filter((i) => OPEN_STATUSES.includes(i.status)).length;

  return (
    <div className="space-y-6 animate-in fade-in duration-200">
      <div className="flex flex-col md:flex-row md:items-center justify-between gap-4 pb-2 border-b border-slate-800/60">
        <div className="space-y-1">
          <h1 className="text-2xl font-bold font-mono tracking-tight text-white flex items-center gap-2">
            <Sparkles className="w-6 h-6 text-cyan-400" /> Self-Healing Center
          </h1>
          <p className="text-xs sm:text-sm text-slate-400 font-mono">
            What broke, why, and the exact selector fix, learned from your last good run.
          </p>
        </div>
        {!offline && (
          <div className="flex items-center gap-3">
            <Badge variant={openCount ? 'warning' : 'success'} size="md" dot>
              {openCount ? `${openCount} open` : 'All clear'}
            </Badge>
            <Button size="sm" variant="outline" onClick={load}>
              <RefreshCw className="w-3.5 h-3.5 mr-1.5" /> Refresh
            </Button>
          </div>
        )}
      </div>

      {offline && (
        <div className="space-y-6">
          <div className="flex items-center gap-3 rounded-lg border border-amber-500/30 bg-amber-500/5 p-3 text-xs text-amber-200 font-mono">
            <WifiOff className="w-4 h-4 shrink-0" />
            Backend not reachable at {API_BASE_URL}. Showing a demo simulation, not real data.
          </div>
          {demo && <HealingPipeline stages={demo.stages} activeStage={demo.currentStage} />}
          {demo && <LiveHealingSimulator />}
        </div>
      )}

      {!offline && incidents.length === 0 && (
        <EmptyState icon={ShieldCheck} title="No incidents yet" description="When a run fails its data contract or looks unusual compared with recent runs, it shows up here with suggested fixes." />
      )}

      {!offline && incidents.length > 0 && (
        <div className="grid grid-cols-1 lg:grid-cols-[280px_1fr] gap-6">
          <div className="space-y-2">
            {incidents.slice(0, 30).map((incident) => (
              <button
                key={incident.id}
                type="button"
                onClick={() => setSelectedId(incident.id)}
                className={cn(
                  'w-full text-left rounded-lg border p-3 transition-colors',
                  incident.id === selectedId ? 'border-cyan-500/40 bg-cyan-500/5' : 'border-slate-800 bg-slate-900/40 hover:border-slate-700'
                )}
              >
                <div className="flex items-center justify-between gap-2">
                  <span className="text-xs font-medium text-slate-200 truncate">{incident.source}</span>
                  <Badge variant={incident.status === 'resolved' ? 'success' : severityVariant(incident.severity)}>
                    {incident.status === 'resolved' ? 'resolved' : incident.severity}
                  </Badge>
                </div>
                <div className="text-[11px] text-slate-500 font-mono mt-1 truncate">{incident.title}</div>
                <div className="text-[10px] text-slate-600 font-mono mt-0.5">{incident.timeAgo}</div>
              </button>
            ))}
          </div>
          {selected && <IncidentDetail incident={selected} />}
        </div>
      )}
    </div>
  );
};
