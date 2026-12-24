import React, { useEffect, useState } from 'react';
import { KeyRound } from 'lucide-react';
import { AUTH_REQUIRED_EVENT, getAccessKey, setAccessKey } from '../../services/auth';
import { Button } from '../ui/Button';

/** Shown over the app when the server answers 401: asks for the access key once. */
export const AccessKeyGate: React.FC = () => {
  const [needed, setNeeded] = useState(false);
  const [value, setValue] = useState('');
  const [error, setError] = useState('');
  const hadKey = Boolean(getAccessKey());

  useEffect(() => {
    const show = () => setNeeded(true);
    window.addEventListener(AUTH_REQUIRED_EVENT, show);
    return () => window.removeEventListener(AUTH_REQUIRED_EVENT, show);
  }, []);

  if (!needed) return null;

  const save = (event: React.FormEvent) => {
    event.preventDefault();
    if (!value.trim()) {
      setError('Enter the access key first');
      return;
    }
    setAccessKey(value.trim());
    window.location.reload();
  };

  return (
    <div className="fixed inset-0 z-[100] flex items-center justify-center bg-slate-950/90 backdrop-blur-sm p-4">
      <form onSubmit={save} className="w-full max-w-sm rounded-xl border border-slate-800 bg-slate-900 p-6 space-y-4 shadow-2xl">
        <div className="flex items-center gap-2 text-white font-semibold">
          <KeyRound className="w-5 h-5 text-cyan-400" /> Access key required
        </div>
        <p className="text-xs text-slate-400 leading-relaxed">
          {hadKey ? 'That key was not accepted. ' : ''}This ScrapeGuard server protects its data. Enter the value of
          SCRAPEGUARD_API_KEY. It is saved in this browser only.
        </p>
        <input
          type="password"
          autoFocus
          aria-label="Access key"
          value={value}
          onChange={(e) => {
            setValue(e.target.value);
            setError('');
          }}
          className="w-full rounded-md border border-slate-700 bg-slate-950 px-3 py-2 text-sm text-white font-mono focus:outline-none focus:border-cyan-500"
        />
        {error && <p className="text-[13px] text-rose-300">{error}</p>}
        <Button type="submit" variant="primary" size="sm" className="w-full">
          Unlock dashboard
        </Button>
      </form>
    </div>
  );
};
