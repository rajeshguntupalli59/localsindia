import { describe, it, expect, vi, beforeEach } from 'vitest';

vi.mock('next/navigation', () => ({
  notFound: () => { throw new Error('NEXT_NOT_FOUND'); },
}));

import { assertKnownCity } from './cityGuard';

const fetchMock = vi.fn();
vi.stubGlobal('fetch', fetchMock);

function citiesResponse(slugs: string[]) {
  return { ok: true, json: async () => slugs.map(slug => ({ slug })) };
}

describe('assertKnownCity', () => {
  beforeEach(() => fetchMock.mockReset());

  it('404s scanner paths without calling the backend', async () => {
    for (const slug of ['.env', 'keycloak.json', '.styleci.yml', 'Hyderabad']) {
      await expect(assertKnownCity(slug)).rejects.toThrow('NEXT_NOT_FOUND');
    }
    expect(fetchMock).not.toHaveBeenCalled();
  });

  it('404s a well-formed slug that is not a city we serve', async () => {
    fetchMock.mockResolvedValue(citiesResponse(['hyderabad']));
    await expect(assertKnownCity('wp-admin')).rejects.toThrow('NEXT_NOT_FOUND');
  });

  it('allows a real city', async () => {
    fetchMock.mockResolvedValue(citiesResponse(['hyderabad']));
    await expect(assertKnownCity('hyderabad')).resolves.toBeUndefined();
  });

  it('fails open when the city list cannot be loaded', async () => {
    fetchMock.mockResolvedValue({ ok: false, json: async () => [] });
    await expect(assertKnownCity('hyderabad')).resolves.toBeUndefined();
  });
});
