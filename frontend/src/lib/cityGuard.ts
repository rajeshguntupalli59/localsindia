import { notFound } from 'next/navigation';

const API_BASE = process.env.NEXT_PUBLIC_API_URL ?? 'https://localsindia-backend-in.azurewebsites.net';

export const CITY_SLUG_RE = /^[a-z0-9-]+$/;

// Slugs of the cities LocalsIndia serves, or null when the API can't be
// reached — then we fail open (render as before) rather than 404 every city.
// Cached for an hour, so calling this per request costs no backend traffic.
export async function activeCitySlugs(): Promise<Set<string> | null> {
  try {
    const res = await fetch(`${API_BASE}/api/v1/cities`, { next: { revalidate: 3600 } });
    if (!res.ok) return null;
    const cities: { slug: string }[] = await res.json();
    return Array.isArray(cities) && cities.length > 0 ? new Set(cities.map(c => c.slug)) : null;
  } catch {
    return null;
  }
}

// 404 for anything that isn't a city we serve, BEFORE any per-city backend call.
// Must be called by the page and generateMetadata too, not only the layout:
// Next renders layout and page in parallel, so a layout-only notFound() still
// let vulnerability scanners (/.env, /keycloak.json, ...) trigger ~10 backend
// calls each — bursts of 700+ req/min that stalled the B1 backend (2026-11-30).
export async function assertKnownCity(slug: string): Promise<void> {
  if (!CITY_SLUG_RE.test(slug)) notFound();
  const slugs = await activeCitySlugs();
  if (slugs && !slugs.has(slug)) notFound();
}
