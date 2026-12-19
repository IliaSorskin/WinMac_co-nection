// Совмещение графики с видео у врача (F6): обновления привязаны ко времени кадра,
// показывается то, время которого соответствует текущему воспроизводимому кадру.
export class FaceSync {
  private buf: any[] = [];
  lastSeq = 0;
  delayMs = 150;

  push(u: any, serverNow: number) {
    if (typeof u.seq !== "number" || u.seq <= this.lastSeq) return; // переставленные и повторы
    if (typeof u.ts !== "number" || serverNow - u.ts > 2000) return; // просроченные
    this.lastSeq = u.seq;
    this.buf.push(u);
    if (this.buf.length > 64) this.buf.shift();
  }

  reset() {
    this.buf = [];
    this.lastSeq = 0;
  }

  /** Вернуть {data, stale}: data — для отрисовки или null (графика скрыта). */
  pick(serverNow: number): { data: any | null; stale: boolean; latest: any | null } {
    const target = serverNow - this.delayMs;
    let chosen: any = null;
    for (const u of this.buf) {
      if (u.ts <= target) chosen = u;
      else break;
    }
    if (!chosen && this.buf.length) chosen = this.buf[0];
    while (this.buf.length > 1 && this.buf[1].ts <= target) this.buf.shift();
    const latest = this.buf[this.buf.length - 1] || chosen;
    if (!chosen) return { data: null, stale: false, latest: null };
    const age = target - chosen.ts;
    const freshAge = serverNow - (latest?.ts ?? chosen.ts);
    if (freshAge > 2000) return { data: null, stale: true, latest };
    if (age > 500) return { data: null, stale: false, latest };
    return { data: chosen, stale: false, latest };
  }

  /** Оценка задержки воспроизведения по статистике приёма видео. */
  updateDelay(stats: any) {
    const v = stats?.inbound?.video;
    if (!v || !v.jitterBufferEmittedCount) return;
    const jb = (v.jitterBufferDelay / v.jitterBufferEmittedCount) * 1000;
    const oneWay = ((stats.rtt || 0) * 1000) / 2;
    const est = jb + oneWay + 20;
    this.delayMs = Math.max(30, Math.min(1500, 0.8 * this.delayMs + 0.2 * est));
  }
}
