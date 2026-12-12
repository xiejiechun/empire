import assert from "node:assert/strict";
import test from "node:test";
import { liveLinks, liveSignals, marketRevision, quoteChange } from "../src/observation/overseas-live.ts";

const now = Date.parse("2026-12-10T00:00:00+08:00");
const sample = "2026-12-09T15:59:20+00:00";
const close = {archive_day:"2026-12-08", closes:{AMD:100, NVDA:50, MU:80}, calendar:{"2026-12-10":1}};
function quote(symbol,latest,reference_price,observed_at=sample) {
  return {symbol,latest,reference_price,observed_at,volume:1000};
}

test("finds positive and negative moves by strength and aligns to the next A-share session", () => {
  const result=liveSignals([quote("AMD","102","100"), quote("NVDA","47.5","50"),quote("MU","81","80")],close,2,now);
  assert.equal(result.state,"active");
  assert.deepEqual(result.signals.map(s=>[s.row.symbol,s.change]),[["NVDA",-5],["AMD",2]]);
  assert.equal(result.checked,3);
  assert.equal(result.sessionDay,"2026-12-09");
  assert.equal(result.target,"2026-12-10");
});

test("suppresses stale, future and inconsistent snapshots", () => {
  const row=quote("AMD",109,100);
  for (const [rows,clock] of [
    [[row],Date.parse(sample)+180001],
    [[row],Date.parse(sample)-1],
    [[row,quote("NVDA",45,50,"2026-12-09T15:59:21Z")],now],
  ]) {
    const result=liveSignals(rows,close,2,clock);
    assert.equal(result.state,"stale");
    assert.deepEqual(result.signals,[]);
  }
  assert.equal(liveSignals([],close,2,now).state,"empty");
});

test("uses NY standard/daylight time and clears signals outside the regular window", () => {
  const checkAt=(iso)=>{
    const clock=Date.parse(iso);
    return liveSignals([quote("AMD",109,100,new Date(clock).toISOString())],close,2,clock);
  };
  assert.equal(checkAt("2026-12-09T22:29:59+08:00").state,"outside");
  assert.equal(checkAt("2026-12-09T22:30:00+08:00").state,"active");
  assert.equal(checkAt("2026-12-10T05:00:00+08:00").state,"outside");
  assert.equal(checkAt("2026-12-12T23:00:00+08:00").state,"outside");
  assert.equal(marketRevision(Date.parse("2026-06-09T21:29:59+08:00")),0);
  assert.equal(marketRevision(Date.parse("2026-06-09T21:30:00+08:00")),Date.parse("2026-06-09"));
  assert.equal(liveSignals([quote("AMD",109,100,"2026-12-09T14:29:50Z")],close,2,
    Date.parse("2026-12-09T14:30:10Z")).state,"outside");
});

test("carryovers and bad inputs stay out of the candidate list", () => {
  const rows=[quote("AMD","109","94"),quote("NVDA",0,50),quote("MU",89,null)];
  assert.equal(liveSignals(rows,close,2,now).state,"unchecked");
  assert.equal(liveSignals([quote("AMD",104,100)],{...close,archive_day:"2026-12-09"},2,now).state,"unchecked");
  assert.equal(liveSignals([quote("AMD",104,100)],{...close,archive_day:"2026-11-08"},2,now).state,"unchecked");
  assert.equal(quoteChange(quote("AMD",109,0)),null);
  const flat=liveSignals([quote("AMD",101.99,100)],close,2,now);
  assert.equal(flat.state,"active");
  assert.deepEqual(flat.signals,[]);
});

test("A-share holidays are skipped only with complete calendar entries", () => {
  const rows=[quote("AMD",104,100)];
  assert.equal(liveSignals(rows,{...close,calendar:{"2026-12-10":0,"2026-12-11":1}},2,now).target,"2026-12-11");
  assert.equal(liveSignals(rows,{...close,calendar:{"2026-12-11":1}},2,now).target,null);
});

test("maps only the selected US ticker and deduplicates A shares in favor of verified commercial evidence", () => {
  const named={commercial:true,kind:"点名供货",role:"交付"};
  const peer={commercial:false,kind:"产业对照",role:"同业"};
  const links=liveLinks("AMD",{
    stocks:{A:{name:"甲"},B:{name:"乙"},C:{name:"丙"}},
    paths:[
      {name:"对照",members:{AMD:{A:[peer],B:[peer]}, NVDA:{C:[named]}}},
      {name:"商业",members:{AMD:{A:[peer,named]}}},
    ],
  });
  assert.deepEqual(links.map(r=>[r.code,r.kind,r.path]),[["A","点名供货","商业"],["B","产业对照","对照"]]);
});
