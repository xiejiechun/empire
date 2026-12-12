/** Position a short label at its date, clear of adjacent candles and earlier labels. */
export type EventLabel = {
  index: number; kind: 'expiry'|'etf'|'operation'|'maturity'|'macro'; label: string; detail: string;
};
export function positionLabels(events: EventLabel[], candles: ({top: number; bottom: number} | null)[],
  left: number, width: number, step: number, floor: number) {
  const occupied: {left: number; right: number; y: number}[] = [];
  return events.map(event => {
    const above = event.kind !== 'operation';
    const cx = left + (event.index + .5) * step;
    const labelWidth = [...event.label].reduce((w, c) => w + (c.charCodeAt(0) > 127 ? 12 : 7), 5);
    const tx = Math.max(left + labelWidth / 2, Math.min(width - labelWidth / 2 - 3, cx));
    const x0 = tx - labelWidth / 2, x1 = tx + labelWidth / 2;
    const from = Math.max(0, Math.floor((x0-left)/step));
    const to = Math.min(candles.length, Math.ceil((x1-left)/step));
    const candle = candles[event.index];
    const nearby = candles.slice(from,to).filter(c => c !== null);
    const cy = candle
      ? (above ? candle.top - (event.kind === 'maturity' ? 17 : 6) : candle.bottom + 8)
      : floor - (above ? 6 : 22);
    const edge = candle && nearby.length
      ? (above ? Math.min(...nearby.map(c=>c.top)) : Math.max(...nearby.map(c=>c.bottom)))
      : cy;
    const first = above ? Math.min(cy-11,edge-14) : Math.max(cy+14,edge+18);
    const direction = above ? -1 : 1;
    let labelY: number | undefined;
    while (occupied.length && occupied[0].right < x0-100) occupied.shift();
    for (let n=0;n<6;n++) {
      const y = first + direction*n*16;
      if (y < 13 || y > floor-5) break;
      if (occupied.some(b => x0 < b.right+3 && x1 > b.left-3 && Math.abs(y-b.y) < 15)) continue;
      occupied.push({left:x0,right:x1,y});
      labelY=y;
      break;
    }
    return {...event,cx,cy,tx,labelY};
  });
}
