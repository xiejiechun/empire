import assert from "node:assert/strict";
import test from "node:test";
import {assessPrice, liveQuotes, priceAt, shortlist, verdict} from "../src/observation/enso-investment.ts";

const day = "2026-12-11";
function company(code, options={}) {
  return {
    unified_code:code, price:"10", closes:[...Array(59).fill("9"),"10"],
    earnings:{net_profit:"120", previous_profit:"100"},
    valuation:{current:20,median:15}, ...options,
  };
}
const base = {date:day, investment:{expected_day:day,benchmark:Array(60).fill("10")}};
const supported = {count:5,up:3,typical:10};
const short = {count:2,up:2,typical:null};
const cheap = {closes:[...Array(59).fill("12"),"10"],valuation:{current:8,median:10}};
const scenarios = {low:-10,lower_quartile:-5,base_low:4,middle:8,base_high:12,
  upper_quartile:15,high:30,recent_low:8,recent_high:13,recent_count:252};
const history = {...supported,scenarios,progress:5};

test("live move uses the source reference, fixed scenarios use the current trade as denominator",()=>{
  const observed_at = "2026-12-14T10:05:00+08:00";
  const now = Date.parse(observed_at);
  const item = {latest:"12",previous_close:"10",volume:"100"};
  const data = {observed_at,rows:{A:item,B:{...item,volume:"0"},C:{...item,previous_close:null}}};
  const quotes = liveQuotes(data,now+500);
  assert.equal(quotes.get("A").move.toFixed(2),"20.00");
  const [row] = shortlist({...base,rows:[company("A")]},{day,stocks:{A:history}},quotes);
  assert.equal(row.assessment.middle.toFixed(2),"-10.00");
  assert.equal(row.assessment.progress.toFixed(2),"26.00");
  assert.equal(row.assessment.position,80);
  assert.equal(row.assessment.label,"等待回落");
  assert.deepEqual(row.assessment.base.map(n=>n.toFixed(2)),["-13.33","-6.67"]);
  assert.equal(quotes.has("B"),false);
  assert.equal(quotes.get("C").move,null);
  assert.equal(liveQuotes(data,now+30001).size,0);
  assert.equal(liveQuotes(data,now-1).size,0);
  assert.equal(liveQuotes({...data,issue:"过期"},now).size,0);
});

test("the same historical shortlist can require a pullback, lose its discount or have conflicting references",()=>{
  const [row] = shortlist({...base,rows:[company("A")]},{day,stocks:{A:history}});
  assert.equal(row.assessment.label,"上行不足");
  assert.equal(row.assessment.equalPrice,9.9);
  assert.equal(assessPrice(row,9.9).watch,true);
  assert.equal(assessPrice(row,9).label,"核查异动");
  assert.equal(assessPrice(row,10.9).conflict,true);
  assert.equal(assessPrice(row,0),null);
  assert.equal(assessPrice(row,Infinity),null);
  const valuation = {current:8,median:8.1,eps:1.25};
  const [value] = shortlist({...base,rows:[company("A",{...cheap,valuation})]},{day,stocks:{A:history}});
  assert.equal(assessPrice(value,10.3).label,"复核估值");
  assert.equal(value.assessment.price,10);
});

test("live opportunities rank by current evidence, restrict small samples, and pause on a changed reference",()=>{
  const report = {...base,rows:[company("A"),company("B"),company("C"),company("D"),company("E")]};
  const period = {day,stocks:{A:history,B:{...history,...short},C:history,D:history,E:history}};
  const quote = (latest, previous="10")=>({latest, previous});
  const quotes = new Map([["A",quote("11")],["B",quote("9.1")],["C",quote("9.7")],["D",quote("9.5","9")]]);
  const rows = shortlist(report,period,quotes);
  assert.deepEqual(rows.map(r=>r.stock.unified_code),["C","B","A","D","E"]);
  assert.deepEqual(rows.map(r=>r.assessment?.label),["重点关注","跟踪趋势","等待回落",undefined,"上行不足"]);
  assert.equal(rows[1].assessment.episode,null);
  assert.equal(rows[3].mismatch,true);
  assert.equal(rows[3].assessment,null);
  assert.equal(rows[4].assessment.price,10);
});

test("paired episodes compare progress including ties and reprice without subtracting gains twice",()=>{
  const rows = [
    {prior:5,value:10},{prior:6,value:-30},{prior:8,value:19},{prior:7,value:2},
    {prior:2,value:23},{prior:9,value:null},{prior:null,value:18},
  ];
  const record = {...history,rows,paired_count:5};
  const [row] = shortlist({...base,rows:[company("A")]},{day,stocks:{A:record}});
  const result = row.assessment.comparable;
  assert.deepEqual([result.count,result.ahead,result.median,result.up,result.worst],[4,1,6,3,-30]);
  const trial = assessPrice(row,10.05);
  assert.equal(trial.comparable.median,2);
  assert.equal(trial.episode.toFixed(2),"9.45");
  assert.equal(assessPrice(row,10.2).comparable.median,null);
  assert.equal(assessPrice({...row,history:{...record,progress:null}},10).comparable,null);
});

test("trend alone can qualify with short history, cheapness alone requires supporting episodes",()=>{
  const report = {...base,rows:[company("A"),company("B",cheap),company("C",cheap),company("D")]};
  const period = {day,stocks:{A:short,B:short,C:supported,D:{count:6,up:0,typical:-20}}};
  const rows = shortlist(report,period);
  assert.deepEqual(rows.map(r=>r.stock.unified_code),["C","A","B","D"]);
  assert.deepEqual(rows.map(verdict),["优先研究","趋势候选","等待验证","等待验证"]);
  assert.equal(priceAt("23.40",12.301955),"26.28 元");
  assert.equal(priceAt("23.40",null),"—");
});

test("stale signals, missing price, nonpositive basis and cost controls cannot enter the shortlist",()=>{
  const period = {day,stocks:{A:supported}};
  for(const options of [{role:"成本对照"},{price:null},{earnings:{net_profit:"120",previous_profit:"0"}}]) {
    assert.equal(shortlist({...base,rows:[company("A",options)]},period)[0].candidate,false);
  }
  const report = {...base,rows:[company("A")]};
  for(const snapshot of [undefined,{...period,day:"2026-12-10"}]) {
    assert.equal(shortlist(report,snapshot)[0].candidate,false);
  }
  assert.equal(shortlist({...report,date:"2026-12-10"},period)[0].candidate,false);
});
