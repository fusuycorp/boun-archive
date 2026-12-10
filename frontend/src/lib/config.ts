import { env } from '$env/dynamic/public';
import { browser } from '$app/environment';

const LOOPBACK_OR_INTERNAL_HOSTS = new Set([
  'localhost',
  '127.0.0.1',
  '::1',
  '[::1]',
  '0.0.0.0',
  'backend'
]);

function tryParseUrl(raw?: string | null): URL | null {
  if (!raw) return null;
  try {
    return new URL(raw);
  } catch {
    return null;
  }
}

function isLoopbackHost(hostname: string): boolean {
  const clean = hostname.trim().toLowerCase();
  return clean === 'localhost' || clean === '127.0.0.1' || clean === '::1' || clean === '[::1]';
}

function isApiPath(pathname: string): boolean {
  return pathname === '/api' || pathname.startsWith('/api/');
}

export interface ResolveApiBaseOptions {
  isBrowser: boolean;
  publicApiUrl?: string;
  publicBaseUrl?: string;
  browserHostname?: string;
}

/**
 * Resolves the API base URL.
 * - In the browser: If PUBLIC_API_URL points to a loopback/internal host (e.g. localhost, 127.0.0.1, backend:8000)
 *   while the user is accessing from a remote domain/host, automatically fallback to '/api' so requests route
 *   through the reverse proxy.
 * - On server (SSR): Prefer '/api' when PUBLIC_API_URL points to loopback/internal hosts or matches PUBLIC_BASE_URL
 *   so SvelteKit handleFetch intercepts cleanly.
 */
export function resolveApiBaseFromEnv(opts: ResolveApiBaseOptions): string {
  const configured = opts.publicApiUrl?.trim().replace(/\/+$/, '');
  if (!configured) return '/api';
  if (configured.startsWith('/')) return configured;

  const parsedApi = tryParseUrl(configured);
  if (!parsedApi) return configured;

  const apiHostname = parsedApi.hostname.trim().toLowerCase();

  if (opts.isBrowser) {
    if (LOOPBACK_OR_INTERNAL_HOSTS.has(apiHostname)) {
      const browserHost = opts.browserHostname?.trim().toLowerCase() ?? '';
      if (browserHost && !isLoopbackHost(browserHost)) {
        return '/api';
      }
    }
    return configured;
  }

  const parsedBase = tryParseUrl(opts.publicBaseUrl?.trim());
  const matchesBaseOrigin = Boolean(parsedBase && parsedApi.origin === parsedBase.origin);
  if ((LOOPBACK_OR_INTERNAL_HOSTS.has(apiHostname) || matchesBaseOrigin) && isApiPath(parsedApi.pathname)) {
    return parsedApi.pathname.replace(/\/+$/, '') || '/api';
  }

  return configured;
}

export interface RewriteSsrUrlOptions {
  requestUrl: string;
  eventOrigin: string;
  internalApiUrl?: string;
  publicApiUrl?: string;
  publicBaseUrl?: string;
}

/**
 * Rewrites SSR API requests (same-origin /api*, configured PUBLIC_API_URL,
 * PUBLIC_BASE_URL/api*, or loopback /api*) to INTERNAL_API_URL.
 */
export function rewriteSsrApiUrl(opts: RewriteSsrUrlOptions): string | null {
  const reqUrl = tryParseUrl(opts.requestUrl);
  if (!reqUrl) return null;

  const internalBase = (opts.internalApiUrl?.trim() || 'http://backend:8000').replace(/\/+$/, '');

  // 1. Same-origin /api or /api/*
  if (reqUrl.origin === opts.eventOrigin && isApiPath(reqUrl.pathname)) {
    const suffix = reqUrl.pathname.slice(4) || '/';
    return `${internalBase}${suffix}${reqUrl.search}`;
  }

  // 2. Configured PUBLIC_API_URL (e.g. http://localhost/api, https://bountools.com/api, http://backend:8000)
  const configuredApi = tryParseUrl(opts.publicApiUrl?.trim());
  if (configuredApi && reqUrl.origin === configuredApi.origin) {
    const basePath = configuredApi.pathname.replace(/\/+$/, '');
    if (basePath === '' || reqUrl.pathname === basePath || reqUrl.pathname.startsWith(`${basePath}/`)) {
      const rawSuffix = basePath ? reqUrl.pathname.slice(basePath.length) : reqUrl.pathname;
      const suffix = rawSuffix ? (rawSuffix.startsWith('/') ? rawSuffix : `/${rawSuffix}`) : '/';
      return `${internalBase}${suffix}${reqUrl.search}`;
    }
  }

  // 3. Configured PUBLIC_BASE_URL/api*
  const configuredBase = tryParseUrl(opts.publicBaseUrl?.trim());
  if (configuredBase && reqUrl.origin === configuredBase.origin && isApiPath(reqUrl.pathname)) {
    const suffix = reqUrl.pathname.slice(4) || '/';
    return `${internalBase}${suffix}${reqUrl.search}`;
  }

  // 4. Loopback /api* (http(s)://localhost[:port]/api*, http(s)://127.0.0.1[:port]/api*, [::1])
  if (isLoopbackHost(reqUrl.hostname) && isApiPath(reqUrl.pathname)) {
    const suffix = reqUrl.pathname.slice(4) || '/';
    return `${internalBase}${suffix}${reqUrl.search}`;
  }

  return null;
}

function resolveApiBase(): string {
  return resolveApiBaseFromEnv({
    isBrowser: browser,
    publicApiUrl: env.PUBLIC_API_URL,
    publicBaseUrl: env.PUBLIC_BASE_URL,
    browserHostname: browser ? window.location.hostname : undefined
  });
}

export const API_BASE = resolveApiBase();

