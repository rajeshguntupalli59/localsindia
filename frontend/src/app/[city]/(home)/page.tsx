import { listingPath } from '@/lib/utils';
import type { Metadata } from 'next';
import { notFound } from 'next/navigation';
import type { Business, City, Listing, Locality } from '@/lib/types';
import { MIN_AREA_BUSINESSES } from '@/lib/seoCategories';
import { regionalPhraseFor } from '@/lib/regionalSeo';
import { loadCitySeo } from '@/lib/seo';
import CityHomeClient from './CityHomeClient';
import CityExplore from '@/components/city-explore/CityExplore';
import { serializeJsonLd } from '@/lib/jsonLd';
import { assertKnownCity } from '@/lib/cityGuard';

const API_BASE = process.env.NEXT_PUBLIC_API_URL ?? 'https://localsindia-backend-in.azurewebsites.net';

// Cities with fewer real listings than this are kept out of the Google index —
// a thin/empty city page hurts trust and drags down the whole domain's SEO.
// Deliberately low: the site isn't indexed by Google at all yet (P0 priority is
// getting *any* real content indexed), and most seeded cities only have 10-30
// listings today. This just keeps the ~410 completely unseeded (0-listing)
// cities out of the index — raise this once inventory per city grows.
const MIN_LISTINGS_FOR_INDEX = 3;
const MIN_BUSINESSES_FOR_INDEX = 10;

// [city]/layout.tsx turns backend trouble into a real 500 before this runs;
// never treat a failed fetch as "no such city" (that served a noindex page for a good city).
async function fetchCity(citySlug: string): Promise<City> {
  const res = await fetch(`${API_BASE}/api/v1/cities/${citySlug}`, { next: { revalidate: 3600 } });
  if (res.status === 404) notFound();
  if (!res.ok) throw new Error(`city ${citySlug}: backend ${res.status}`);
  return await res.json();
}

async function fetchTodayCount(citySlug: string): Promise<number> {
  try {
    const res = await fetch(`${API_BASE}/api/v1/cities/${citySlug}/listings/today-count`, { next: { revalidate: 3600 } });
    if (!res.ok) return 0;
    const data = await res.json();
    return data.count ?? 0;
  } catch {
    return 0;
  }
}

async function fetchTrending(citySlug: string): Promise<Listing[]> {
  try {
    const res = await fetch(`${API_BASE}/api/v1/cities/${citySlug}/listings/trending`, { next: { revalidate: 3600 } });
    if (!res.ok) return [];
    const data = await res.json();
    return Array.isArray(data) ? data : [];
  } catch {
    return [];
  }
}

async function fetchFresh(citySlug: string): Promise<Listing[]> {
  try {
    const res = await fetch(
      `${API_BASE}/api/v1/cities/${citySlug}/listings?status=active&sort=newest&page_size=20`,
      { next: { revalidate: 3600 } },
    );
    if (!res.ok) return [];
    const data = await res.json();
    return Array.isArray(data) ? data : [];
  } catch {
    return [];
  }
}

// null = the backend failed, so we don't know (never a reason to noindex the city)
async function fetchBusinessSample(slug: string): Promise<unknown[] | null> {
  try {
    const res = await fetch(`${API_BASE}/api/v1/businesses?city_slug=${slug}&page_size=${MIN_BUSINESSES_FOR_INDEX}`,
      { next: { revalidate: 3600 } });
    if (!res.ok) return null;
    const data = await res.json();
    return Array.isArray(data) ? data : [];
  } catch {
    return null;
  }
}

export async function generateMetadata(
  { params }: { params: { city: string } }
): Promise<Metadata> {
  await assertKnownCity(params.city);
  const city = await fetchCity(params.city);

  // agents/seo_agent.py generates richer, city-specific copy + keywords for
  // cities that qualify for Google's index (see MIN_LISTINGS_FOR_INDEX) —
  // use it when available. Most cities won't have one yet, so fall back to
  // the plain template + regional-language keyword (regionalSeo.ts) below.
  const citySeo = loadCitySeo(params.city);
  const regionalPhrase = regionalPhraseFor(city.lang_default);

  const title = citySeo?.titleTag
    || (regionalPhrase
      ? `${city.name} Classifieds — Tiffin, PG, Jobs & More | LocalsIndia · ${regionalPhrase}`
      : `${city.name} Classifieds — Tiffin, PG, Jobs & More | LocalsIndia`);
  const description = citySeo?.metaDescription
    || (regionalPhrase
      ? `Buy, sell and find PGs, tiffin services, jobs and local services in ${city.name}, ${city.state}. Free to post, contact sellers directly on WhatsApp. ${regionalPhrase}.`
      : `Buy, sell and find PGs, tiffin services, jobs and local services in ${city.name}, ${city.state}. Free to post, contact sellers directly on WhatsApp.`);
  const ogTitle = citySeo?.ogTitle || title;
  const ogDescription = citySeo?.ogDescription || description;
  const keywords = citySeo
    ? [citySeo.focusKeyword, ...citySeo.secondaryKeywords, ...citySeo.longTailKeywords].filter(Boolean)
    : undefined;

  // Index once the city has real content: a few listings, or enough real
  // local businesses (the business directory is linked from the city page).
  const [fresh, businesses] = await Promise.all([fetchFresh(params.city), fetchBusinessSample(params.city)]);
  const shouldIndex = fresh.length >= MIN_LISTINGS_FOR_INDEX || businesses === null || businesses.length >= MIN_BUSINESSES_FOR_INDEX;

  return {
    title,
    description,
    keywords,
    openGraph: {
      title: ogTitle,
      description: ogDescription,
      url: `https://www.localsindia.com/${params.city}`,
      siteName: 'LocalsIndia',
      type: 'website',
      images: [{ url: '/logo.png', width: 1200, height: 630, alt: 'LocalsIndia' }],
    },
    twitter: { card: 'summary_large_image', title: ogTitle, description: ogDescription, images: ['/logo.png'] },
    alternates: {
      canonical: `https://www.localsindia.com/${params.city}`,
    },
    robots: { index: shouldIndex, follow: true },
  };
}

async function getJson<T>(url: string, fallback: T): Promise<T> {
  try {
    const res = await fetch(url, { next: { revalidate: 3600 } });
    return res.ok ? await res.json() : fallback;
  } catch {
    return fallback;
  }
}

export default async function CityHomePage({ params }: { params: { city: string } }) {
  await assertKnownCity(params.city);
  const [city, todayCount, trending, fresh, counts, allCities, localities, popular, events] = await Promise.all([
    fetchCity(params.city),
    fetchTodayCount(params.city),
    fetchTrending(params.city),
    fetchFresh(params.city),
    getJson<Record<string, number>>(`${API_BASE}/api/v1/businesses/counts?city_slug=${params.city}`, {}),
    getJson<City[]>(`${API_BASE}/api/v1/cities`, []),
    getJson<Locality[]>(`${API_BASE}/api/v1/businesses/localities?city_slug=${params.city}`, []),
    fetchBusinessSample(params.city),   // same request as generateMetadata's, so it's de-duplicated
    getJson<unknown[]>(`${API_BASE}/api/v1/events?city_slug=${params.city}`, []),
  ]);

  const areas = localities.filter(l => l.count >= MIN_AREA_BUSINESSES).slice(0, 30);
  const nearby = allCities.filter(c => c.state === city.state && c.slug !== city.slug).slice(0, 15);

  const jsonLd = {
    '@context': 'https://schema.org',
    '@type': 'ItemList',
    name: `Listings in ${city.name}`,
    url: `https://www.localsindia.com/${params.city}`,
    numberOfItems: fresh.length,
    itemListElement: fresh.slice(0, 10).map((l, i) => ({
      '@type': 'ListItem',
      position: i + 1,
      name: l.title,
      url: `https://www.localsindia.com${listingPath(l)}`,
    })),
  };

  // Complements the ItemList block above (different @type — WebPage vs
  // ItemList — multiple JSON-LD blocks per page is valid), only present for
  // cities agents/seo_agent.py has generated content for.
  const citySeo = loadCitySeo(params.city);

  return (
    <>
      <script
        type="application/ld+json"
        dangerouslySetInnerHTML={{ __html: serializeJsonLd(jsonLd) }}
      />
      {citySeo?.jsonLd && Object.keys(citySeo.jsonLd).length > 0 && (
        <script
          type="application/ld+json"
          dangerouslySetInnerHTML={{ __html: serializeJsonLd(citySeo.jsonLd) }}
        />
      )}
      <CityHomeClient
        key={params.city}   // fresh state per city — it trusts the server data below
        initialCity={city}
        initialTodayCount={todayCount}
        initialTrending={trending}
        initialFresh={fresh}
        hasEvents={events.length > 0}
        explore={<CityExplore city={city} counts={counts} nearby={nearby} areas={areas} popular={((popular ?? []) as Business[]).slice(0, 6)} />}
      />
    </>
  );
}
