import { describe, expect, it } from 'vitest';
import { ChartMetaSchema } from '../api/schemas';

const meta = {
  code: '2330', status: 'OK', available: true, days: 90, dark: true,
  generation: 'fd8ec9f9dcab4524b4e0bff32324619f',
};

describe('chart receipts', () => {
  it('keeps the version needed by both download requests', () => {
    expect(ChartMetaSchema.parse(meta).generation).toBe(meta.generation);
    expect(ChartMetaSchema.safeParse({ ...meta, generation: 'v1&refresh=true' }).success).toBe(false);
  });

  it('accepts an unavailable chart without a receipt', () => {
    expect(ChartMetaSchema.parse({
      status: 'DATA_UNAVAILABLE', available: false, code: '2330', days: 120, dark: true,
    }).generation).toBeUndefined();
  });
});
