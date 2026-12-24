import { useEffect, useState } from 'react';
import { DashboardStats } from '../types';
import { API_BASE_URL } from './api';
import { authHeaders, checkAuth } from './auth';

export interface LiveSummary {
  online: boolean | null; // null while the first check is running
  stats: DashboardStats | null;
  sources: number;
}

/** Real numbers for the layout chrome (sidebar, header). Refreshes every 30 seconds. */
export function useLiveSummary(): LiveSummary {
  const [summary, setSummary] = useState<LiveSummary>({ online: null, stats: null, sources: 0 });

  useEffect(() => {
    let cancelled = false;
    const load = async () => {
      try {
        const [dashboard, system] = await Promise.all(
          ['/api/dashboard', '/api/system'].map((path) =>
            fetch(`${API_BASE_URL}${path}`, { headers: authHeaders(), signal: AbortSignal.timeout(3000) }).then((r) => {
              checkAuth(r);
              if (!r.ok) throw new Error(String(r.status));
              return r.json();
            })
          )
        );
        if (!cancelled) setSummary({ online: true, stats: dashboard.stats, sources: system.sources });
      } catch {
        if (!cancelled) setSummary({ online: false, stats: null, sources: 0 });
      }
    };
    load();
    const timer = setInterval(load, 30000);
    return () => {
      cancelled = true;
      clearInterval(timer);
    };
  }, []);

  return summary;
}

export function compactNumber(value: number): string {
  return value >= 1000 ? `${(value / 1000).toFixed(1)}k` : String(value);
}
