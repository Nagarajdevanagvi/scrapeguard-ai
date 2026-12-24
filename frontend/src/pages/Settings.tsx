import React, { useEffect, useState } from 'react';
import { live, API_BASE_URL } from '../services/api';
import { Schedule, Scraper, SystemStatus } from '../types';
import { Card } from '../components/ui/Card';
import { Badge } from '../components/ui/Badge';
import { LoadingState } from '../components/ui/LoadingState';
import { cn } from '../lib/utils';
import { Bell, KeyRound, CalendarClock, Plug, WifiOff, Copy, Check, Database } from 'lucide-react';

type Snippet = { id: string; label: string; code: string };

function snippets(base: string): Snippet[] {
  return [
    {
      id: 'python',
      label: 'Python',
      code: `pip install ./sdk/python   # PyPI: pip install scrapeguard

export SCRAPEGUARD_URL=${base}
export SCRAPEGUARD_API_KEY=...        # if the server requires one

from scrapeguard import report
report("naukri-jobs", jobs, tool="playwright", pages=[(url, html)])`,
    },
    {
      id: 'scrapy',
      label: 'Scrapy',
      code: `# settings.py (no spider changes)
ITEM_PIPELINES = {"scrapeguard.scrapy_pipeline.ScrapeGuardPipeline": 900}
SCRAPEGUARD_URL = "${base}"
SCRAPEGUARD_API_KEY = "..."           # if the server requires one
SCRAPEGUARD_SOURCE = "naukri-jobs"    # optional, defaults to the spider name`,
    },
    {
      id: 'apify',
      label: 'Apify',
      code: `Apify Console > your Actor > Integrations > Webhook
URL:      ${base}/api/integrations/apify?source=<source name>
Events:   ACTOR.RUN.SUCCEEDED (+ FAILED, TIMED_OUT, ABORTED)
Headers:  {"X-ScrapeGuard-Key": "<SCRAPEGUARD_API_KEY>"}

Server needs APIFY_TOKEN to download the run's dataset.`,
    },
    {
      id: 'http',
      label: 'Any language',
      code: `curl -X POST ${base}/api/ingest \\
  -H 'Content-Type: application/json' \\
  -H "X-ScrapeGuard-Key: $SCRAPEGUARD_API_KEY" \\
  -d '{"source": "naukri-jobs", "tool": "node", "records": [{"title": "...", "company": "..."}]}'`,
    },
  ];
}

const StatusCard: React.FC<{ icon: React.ElementType; title: string; ok: boolean; value: string; hint: string }> = ({ icon: Icon, title, ok, value, hint }) => (
  <Card className="space-y-2">
    <div className="flex items-center justify-between">
      <span className="text-xs text-slate-400 flex items-center gap-2">
        <Icon className="w-4 h-4 text-cyan-400" /> {title}
      </span>
      <Badge variant={ok ? 'success' : 'warning'} dot>{ok ? 'on' : 'off'}</Badge>
    </div>
    <div className="text-sm text-white font-mono">{value}</div>
    <p className="text-[11px] text-slate-500 font-mono leading-relaxed">{hint}</p>
  </Card>
);

function when(iso: string | null): string {
  if (!iso) return '—';
  const date = new Date(iso);
  return Number.isNaN(date.getTime()) ? iso : date.toLocaleString();
}

export const Settings: React.FC = () => {
  const [system, setSystem] = useState<SystemStatus | null>(null);
  const [scrapers, setScrapers] = useState<Scraper[]>([]);
  const [schedules, setSchedules] = useState<Record<string, Schedule>>({});
  const [offline, setOffline] = useState(false);
  const [tab, setTab] = useState('python');
  const [copied, setCopied] = useState(false);

  useEffect(() => {
    Promise.all([live.system(), live.scrapers(), live.schedules()])
      .then(([sys, rows, sched]) => {
        setSystem(sys);
        setScrapers(rows);
        setSchedules(Object.fromEntries(sched.map((s) => [s.source_id, s])));
      })
      .catch(() => setOffline(true));
  }, []);

  const allSnippets = snippets(API_BASE_URL);
  const snippet = allSnippets.find((s) => s.id === tab) ?? allSnippets[0];

  if (!system && !offline) return <LoadingState label="Reading server configuration..." />;

  const channels = system ? Object.entries(system.alerts).filter(([, on]) => on).map(([name]) => name) : [];

  return (
    <div className="space-y-8 animate-in fade-in duration-200">
      <div className="space-y-1 pb-2 border-b border-slate-800/60">
        <h1 className="text-2xl font-bold font-mono tracking-tight text-white">Settings & integrations</h1>
        <p className="text-xs sm:text-sm text-slate-400 font-mono">
          What this ScrapeGuard server is configured to do. Values are set with environment variables (see .env.example).
        </p>
      </div>

      {offline && (
        <div className="flex items-center gap-3 rounded-lg border border-amber-500/30 bg-amber-500/5 p-3 text-xs text-amber-200 font-mono">
          <WifiOff className="w-4 h-4 shrink-0" />
          Backend not reachable at {API_BASE_URL}. Start it with: uvicorn backend.app.main:app --port 8000
        </div>
      )}

      {system && (
        <div className="grid grid-cols-1 sm:grid-cols-2 xl:grid-cols-4 gap-4">
          <StatusCard icon={Bell} title="Alerts" ok={channels.length > 0} value={channels.length ? channels.join(' + ') : 'No channel'} hint="SCRAPEGUARD_SLACK_WEBHOOK_URL, SCRAPEGUARD_DISCORD_WEBHOOK_URL" />
          <StatusCard icon={KeyRound} title="API key" ok={system.apiKeyRequired} value={!system.apiKeyRequired ? 'Not set: anyone can send data' : system.readsProtected ? 'Required for reads and writes' : 'Required for writes; reads are open'} hint="Public server: set SCRAPEGUARD_API_KEY and SCRAPEGUARD_PROTECT_READS=true" />
          <StatusCard icon={CalendarClock} title="Scheduler" ok={system.schedulerRunning} value={`${system.schedules} scheduled of ${system.sources} sources`} hint={`Checks every ${system.schedulerPollSeconds}s. Off per source until scheduled.`} />
          <StatusCard icon={Plug} title="Apify" ok={system.apifyConfigured} value={system.apifyConfigured ? 'Token set' : 'Not connected'} hint="APIFY_TOKEN lets ScrapeGuard download run datasets" />
        </div>
      )}

      {system && (
        <Card className="space-y-4">
          <h2 className="text-sm font-semibold text-white flex items-center gap-2">
            <Database className="w-4 h-4 text-cyan-400" /> Sources
          </h2>
          {scrapers.length === 0 ? (
            <p className="text-xs text-slate-500 font-mono">No sources yet. Report a first run with one of the snippets below.</p>
          ) : (
            <div className="overflow-x-auto">
              <table className="w-full text-xs font-mono">
                <thead>
                  <tr className="text-slate-500 text-left border-b border-slate-800">
                    {['Source', 'Tool', 'Status', 'Health', 'Last run', 'Schedule', 'Next run'].map((h) => (
                      <th key={h} className="py-2 pr-4 font-medium">{h}</th>
                    ))}
                  </tr>
                </thead>
                <tbody>
                  {scrapers.map((s) => {
                    const sched = schedules[s.id];
                    return (
                      <tr key={s.id} className="border-b border-slate-800/60">
                        <td className="py-2.5 pr-4 text-slate-200">{s.name}</td>
                        <td className="py-2.5 pr-4 text-slate-400">{s.proxyNetwork}</td>
                        <td className="py-2.5 pr-4">
                          <Badge variant={s.status === 'healthy' ? 'success' : s.status === 'pending' ? 'default' : 'warning'}>{s.status}</Badge>
                        </td>
                        <td className="py-2.5 pr-4 text-slate-300">{s.healthScore}</td>
                        <td className="py-2.5 pr-4 text-slate-400">{when(s.lastRunTime)}</td>
                        <td className="py-2.5 pr-4 text-slate-400">
                          {sched ? `every ${sched.interval_minutes / 60}h` : s.collectorId && s.collectorId !== 'pending' ? 'manual' : 'pushed by scraper'}
                        </td>
                        <td className="py-2.5 pr-4 text-slate-400">
                          {sched ? when(sched.next_run_at) : '—'}
                          {sched?.last_status === 'failed' && <span className="text-rose-300"> (last failed)</span>}
                        </td>
                      </tr>
                    );
                  })}
                </tbody>
              </table>
            </div>
          )}
        </Card>
      )}

      <Card className="space-y-4">
        <h2 className="text-sm font-semibold text-white flex items-center gap-2">
          <Plug className="w-4 h-4 text-purple-400" /> Connect a scraper
        </h2>
        <div className="flex gap-2 flex-wrap" role="tablist">
          {allSnippets.map((s) => (
            <button
              key={s.id}
              type="button"
              role="tab"
              aria-selected={s.id === tab}
              onClick={() => setTab(s.id)}
              className={cn(
                'px-3 py-1.5 rounded-md text-xs font-mono border transition-colors',
                s.id === tab ? 'border-cyan-500/40 bg-cyan-500/10 text-cyan-200' : 'border-slate-800 text-slate-400 hover:text-slate-200'
              )}
            >
              {s.label}
            </button>
          ))}
        </div>
        <div className="relative">
          <pre className="text-[11px] leading-relaxed text-slate-300 bg-slate-950/70 border border-slate-800 rounded-lg p-4 overflow-x-auto whitespace-pre">{snippet.code}</pre>
          <button
            type="button"
            aria-label="Copy snippet"
            className="absolute top-2 right-2 text-slate-500 hover:text-cyan-300"
            onClick={() => navigator.clipboard?.writeText(snippet.code).then(() => { setCopied(true); setTimeout(() => setCopied(false), 1500); })}
          >
            {copied ? <Check className="w-4 h-4 text-emerald-400" /> : <Copy className="w-4 h-4" />}
          </button>
        </div>
      </Card>
    </div>
  );
};
