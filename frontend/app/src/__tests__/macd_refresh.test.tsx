import { act, fireEvent, render, screen } from '@testing-library/react';
import { MemoryRouter } from 'react-router-dom';
import { afterEach, expect, it, vi } from 'vitest';
import { api } from '../api/client';
import { LocaleProvider } from '../i18n/useLocale';
import Signals from '../pages/Signals';
import { DataProvider, useData } from '../store/DataProvider';

vi.mock('../api/client', () => ({
  withStreamAuth: (url: string) => url,
  api: {
    overview: async () => ({}),
    signals: async () => ({ data: [], meta: null }),
    health: async () => ({ status: 'ok' }),
    performance: vi.fn().mockRejectedValue(new Error('performance unavailable')),
    execution: async () => [],
    pipelineRuns: async () => [],
    factors: async () => ({}),
    strategyHealth: async () => ({}),
    macdCandidatesEnvelope: vi.fn().mockResolvedValue({ status: 'success', meta: null, data: [] }),
  },
}));

function RefreshProbe() {
  const { data, refresh } = useData();
  return (
    <button onClick={() => void refresh()}>
      {data.lastUpdated ? 'synced' : data.failedEndpoints.join(',')}
    </button>
  );
}

afterEach(() => vi.useRealTimers());

it('refreshes MACD on manual and scheduled updates while another endpoint keeps failing', async () => {
  vi.useFakeTimers();
  await act(async () => {
    render(
      <MemoryRouter>
        <LocaleProvider>
          <DataProvider>
            <RefreshProbe />
            <Signals />
          </DataProvider>
        </LocaleProvider>
      </MemoryRouter>,
    );
  });
  const scans = vi.mocked(api.macdCandidatesEnvelope);
  const initial = scans.mock.calls.length;
  expect(initial).toBeGreaterThan(0);
  await act(async () => { fireEvent.click(screen.getByRole('button', { name: 'performance' })); });
  expect(scans).toHaveBeenCalledTimes(initial + 1);
  await act(async () => { await vi.advanceTimersByTimeAsync(60_000); });
  expect(scans).toHaveBeenCalledTimes(initial + 2);
  expect(screen.getByRole('button', { name: 'performance' })).toBeTruthy();
});
