export type Handler<T = any> = (v: T) => void;

export class Emitter {
  private map = new Map<string, Set<Handler>>();
  on(type: string, h: Handler): () => void {
    if (!this.map.has(type)) this.map.set(type, new Set());
    this.map.get(type)!.add(h);
    return () => this.map.get(type)?.delete(h);
  }
  emit(type: string, v?: any) {
    this.map.get(type)?.forEach((h) => {
      try {
        h(v);
      } catch (e) {
        console.error(e);
      }
    });
    this.map.get("*")?.forEach((h) => h({ type, value: v }));
  }
}
