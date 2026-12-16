import assert from "node:assert/strict";
import test from "node:test";
import {ideaList, ordered, nextStep} from "../src/observation/overseas-research.ts";

const event={symbol:"AMD",kind:"点名合作",role:"封测",stage:"dual",commercial:true,status:"watch",us_change:3};
const peer={symbol:"AVGO",kind:"产业对照",role:"光模块",stage:"related",commercial:false,status:"outside",us_change:8};
const risk={symbol:"NVDA",kind:"间接供应",role:"连接",stage:"risk",commercial:true,status:"outside",us_change:-4};
const data={
  board:{rows:[
    {code:"A",links:[event,risk],financial:"priority",accounts:{discount:27}},
    {code:"B",links:[peer],financial:"outside",accounts:{discount:null}},
    {code:"C",links:[{...event,stage:"cash",status:"outside"}],financial:"watch",accounts:{discount:60}},
  ]},
  stocks:{A:{name:"甲"},B:{name:"乙"},C:{name:"丙"}}, names:{AMD:"超威",NVDA:"英伟达",AVGO:"博通"},
};

test("selects an eligible relationship per company, including secondary risks",()=>{
  const choose=(filter,ticker="",term="")=>ideaList(data,filter,["B"],ticker,term).map(r=>r.code+"|"+r.link.symbol);
  assert.deepEqual(choose("研究重点"),["A|AMD","C|AMD"]);
  assert.deepEqual(choose("隔夜催化"),["A|AMD"]);
  assert.deepEqual(choose("风险复核"),["A|NVDA","C|AMD"]);
  assert.deepEqual(choose("业绩支撑"),["A|AMD"]);
  assert.deepEqual(choose("全池","AVGO"),["B|AVGO"]);
  assert.deepEqual(choose("我的跟踪"),["B|AVGO"]);
  for(const query of ["nVda","英 伟 达","连接"])assert.deepEqual(choose("全池","",query),["A|NVDA"]);
  assert.deepEqual(choose("全池","","不存在"),[]);
});

test("preserves the research priority and places missing valuations last in both directions",()=>{
  const rows=ideaList(data,"全池",[]), stages=["dual","cash","related"];
  const codes=(...order)=>ordered(rows,stages,...order).map(r=>r.code);
  assert.deepEqual(codes(),["A","C","B"]);
  assert.deepEqual(codes("discount"),["C","A","B"]);
  assert.deepEqual(codes("discount",true),["A","C","B"]);
  assert.deepEqual(rows.map(r=>r.code),["A","B","C"]);
});

test("explains the pending volume hurdle and identifies a failed response",()=>{
  const b={target:"2026-12-14",limits:{volume:1.2,excess:1},benchmark:1};
  const idea={link:event,stock:{price:"12.51"},cn:{next_volume:180000}};
  assert.match(nextStep(idea,b),/2026-12-14.*12.51 元.*18.0 万股/);
  const failed={...idea,link:{...event,status:"outside",stage:"missed"},cn:{volume:1,change:2}};
  assert.equal(nextStep(failed,b),"成交量低于 1.2 倍。等待新一轮催化。");
  assert.match(nextStep({...failed,link:risk},b),/复核客户需求/);
  const missing={...failed,link:{...event,status:"missing",stage:"quality",trigger:"权息日"}};
  assert.equal(nextStep(missing,b),"权息日");
});

test("late strength requires a qualifying catalyst on the same link and a verified minute block",()=>{
  const drivers={AMD:{minute:null},NVDA:{minute:{tail:2}},AVGO:{minute:{tail:3}}};
  const choose=()=>ideaList({...data,board:{...data.board,drivers}},"尾盘走强",[]).map(r=>r.code);
  assert.deepEqual(choose(),[]);
  drivers.AMD.minute={tail:0.49};
  assert.deepEqual(choose(),[]);
  drivers.AMD.minute.tail=0.5;
  assert.deepEqual(choose(),["A"]);
});
