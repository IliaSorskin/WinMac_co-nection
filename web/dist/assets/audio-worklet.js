// AudioWorklet: моно, понижение частоты до 16 000 Гц, int16 LE, блоки по 20 мс (320 отсчётов).
// Каждые 5 блоков (100 мс) отправляет пакет в основной поток вместе со временем захвата.
class SvyazCapture extends AudioWorkletProcessor {
  constructor() {
    super();
    this.ratio = sampleRate / 16000;
    this.pos = 0;           // дробная позиция в исходном потоке
    this.prev = 0;
    this.acc = new Int16Array(320 * 5);
    this.n = 0;
    this.firstFrame = -1;   // индекс кадра AudioContext первого отсчёта пакета
    this.frame = 0;
    // простой ФНЧ первого порядка перед децимацией
    this.lp = 0;
    this.alpha = Math.min(1, (2 * Math.PI * 7000) / sampleRate / (1 + (2 * Math.PI * 7000) / sampleRate));
  }
  process(inputs) {
    const ch = inputs[0] && inputs[0][0];
    if (!ch) return true;
    for (let i = 0; i < ch.length; i++) {
      const x = ch[i];
      this.lp += this.alpha * (x - this.lp);
      // линейная интерполяция для дробного шага
      while (this.pos <= 1) {
        const v = this.prev + (this.lp - this.prev) * this.pos;
        if (this.n === 0) this.firstFrame = this.frame + i;
        const s = Math.max(-1, Math.min(1, v));
        this.acc[this.n++] = s < 0 ? s * 0x8000 : s * 0x7fff;
        if (this.n === this.acc.length) {
          this.port.postMessage({ pcm: this.acc.buffer, firstFrame: this.firstFrame, now: currentFrame }, [this.acc.buffer]);
          this.acc = new Int16Array(320 * 5);
          this.n = 0;
        }
        this.pos += this.ratio;
      }
      this.pos -= 1;
      this.prev = this.lp;
    }
    this.frame += ch.length;
    return true;
  }
}
registerProcessor("svyaz-capture", SvyazCapture);
