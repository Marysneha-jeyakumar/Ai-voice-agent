// A small in-memory rate limiter. LIMITATION: the counts live in ONE server process.
// With several instances (or a serverless deployment) each keeps its own count, so the
// real limit is higher; a shared store such as Redis would be needed for a strict limit.

export function createLimiter(max: number, windowMs: number, now: () => number = Date.now) {
  const hits = new Map<string, number[]>();

  return {
    check(key: string): { ok: boolean; retryAfterSeconds: number } {
      const current = now();
      const recent = (hits.get(key) ?? []).filter((time) => current - time < windowMs);

      if (recent.length >= max) {
        hits.set(key, recent);
        return { ok: false, retryAfterSeconds: Math.max(1, Math.ceil((recent[0] + windowMs - current) / 1000)) };
      }

      recent.push(current);
      hits.set(key, recent);

      // Forget keys that have gone quiet, so the map cannot grow without limit.
      if (hits.size > 5000) {
        for (const [name, times] of hits) {
          if (times.every((time) => current - time >= windowMs)) hits.delete(name);
        }
      }

      return { ok: true, retryAfterSeconds: 0 };
    },
  };
}

export function positiveInt(value: string | undefined, fallback: number): number {
  const parsed = Number.parseInt(value ?? "", 10);
  return Number.isFinite(parsed) && parsed > 0 ? parsed : fallback;
}
