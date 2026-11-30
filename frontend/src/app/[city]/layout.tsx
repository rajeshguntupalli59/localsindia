import BottomNav from '@/components/bottom-nav/BottomNav';
import { assertKnownCity } from '@/lib/cityGuard';

export const dynamicParams = true;

const API_BASE = process.env.NEXT_PUBLIC_API_URL ?? 'https://localsindia-backend-in.azurewebsites.net';

export default async function CityLayout({
  children,
  params,
}: {
  children: React.ReactNode;
  params: { city: string };
}) {
  // Checked here, above the home page's loading boundary, so an unknown city
  // gets a real 404 status instead of a streamed 200 "soft 404".
  await assertKnownCity(params.city);

  // Also above that boundary: a backend failure for a real city must be a real 500,
  // which Google retries. Below it, the page streams a 200 "not found" marked noindex.
  const city = await fetch(`${API_BASE}/api/v1/cities/${params.city}`, { next: { revalidate: 3600 } });
  if (!city.ok && city.status !== 404) throw new Error(`city ${params.city}: backend ${city.status}`);

  return (
    <>
      <div className="pb-16 md:pb-0">{children}</div>
      <BottomNav citySlug={params.city} />
    </>
  );
}
