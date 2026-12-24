/**
 * Access key for servers that protect reads (SCRAPEGUARD_PROTECT_READS=true).
 * Kept in this browser only; sent as the X-ScrapeGuard-Key header.
 */
const STORAGE_KEY = 'scrapeguard_access_key';
export const AUTH_REQUIRED_EVENT = 'scrapeguard:auth-required';

export function getAccessKey(): string {
  try {
    return localStorage.getItem(STORAGE_KEY) ?? '';
  } catch {
    return '';
  }
}

export function setAccessKey(key: string): void {
  try {
    if (key) localStorage.setItem(STORAGE_KEY, key);
    else localStorage.removeItem(STORAGE_KEY);
  } catch {
    // storage unavailable (private mode): the key lasts until reload
  }
}

export function authHeaders(): Record<string, string> {
  const key = getAccessKey();
  return key ? { 'X-ScrapeGuard-Key': key } : {};
}

/** Call with every API response; tells the app to ask for a key on 401. */
export function checkAuth(response: Response): void {
  if (response.status === 401) window.dispatchEvent(new Event(AUTH_REQUIRED_EVENT));
}
