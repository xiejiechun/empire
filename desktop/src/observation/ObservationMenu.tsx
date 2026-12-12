import { useEffect, useState } from "react";
import { CalendarOutlined, InboxOutlined, RollbackOutlined, ProfileOutlined, LineChartOutlined, FundOutlined, CompassOutlined, RightOutlined } from "@ant-design/icons";
import "./observation-menu.css";

export const featuredTopics = [
  {id:"el-nino",name:"厄尔尼诺"},
  {id:"ai-overseas",name:"海外链"},
];
export const topicPage = (id:string) => "theme_observation/"+id;
type MenuItem = {id:string; name:string; icon:typeof FundOutlined; children?:MenuItem[]};
const groups: {name:string; items:MenuItem[]}[] = [
  {name:"日常观察", items:[
    {id:"observation",name:"多指标观察日历",icon:CalendarOutlined},
    {id:"market_review",name:"每日复盘",icon:ProfileOutlined},
  ]},
  {name:"专题分析", items:[
    {id:"theme_observation",name:"题材观察",icon:FundOutlined,children:featuredTopics.map(t=>({id:topicPage(t.id),name:t.name,icon:CompassOutlined}))},
    {id:"index_events",name:"指数事件图",icon:LineChartOutlined},
    {id:"cycle_comparison",name:"产业行情对照",icon:FundOutlined},
    {id:"viewpoint",name:"里昂马年指南对照",icon:CompassOutlined},
  ]},
];
const items=groups.flatMap(group=>group.items);
export const observationPages=items.flatMap(item=>[item,...(item.children ?? [])].map(({id,name})=>[id,name]));
export const observationOwner=(id:string)=>items.find(item=>item.children?.some(child=>child.id===id))?.id ?? id;
const storageKey = "empire.observation.archived.v1";

export function useObservationArchive() {
  const [archived,setArchived] = useState<string[]>(()=>{
    try {
      const ids:unknown=JSON.parse(localStorage.getItem(storageKey) ?? "null");
      if(Array.isArray(ids)) return items.map(({id})=>id).filter(id=>ids.includes(id));
    } catch { /* Use the initial menu if the saved preference is unavailable. */ }
    return ["viewpoint"];
  });
  const [error,setError]=useState("");
  function change(id:string,archive:boolean) {
    const next=archived.filter(key=>key!==id);
    if(archive) next.push(id);
    try {
      localStorage.setItem(storageKey,JSON.stringify(next));
      setArchived(next);
      setError("");
      return true;
    } catch {
      setError("保存归档设置失败，请检查本机存储后重试。");
      return false;
    }
  }
  return {archived,change,error};
}

export function ObservationMenu({page,navigate,archive}:{
  page:string; navigate:(id:string)=>void; archive:ReturnType<typeof useObservationArchive>;
}) {
  const [archiveOpen,setArchiveOpen]=useState(false);
  const [folded,setFolded]=useState<string[]>([]);
  const {archived,change,error}=archive;
  const owner=observationOwner(page);
  useEffect(()=>{
    if(archived.includes(owner)) setArchiveOpen(true);
    if(page!==owner) setFolded(old=>old.filter(id=>id!==owner));
  },[page,owner,archived]);

  function link(item:MenuItem) {
    const Icon=item.icon;
    return <button className="obs-link" aria-label={item.name} title={item.name}
      aria-current={item.id===page?"page":undefined} onClick={()=>navigate(item.id)}>
      <Icon/><span>{item.name}</span></button>;
  }
  function entry(item:MenuItem,stored:boolean) {
    const open=!folded.includes(item.id);
    return <li key={item.id} className="obs-entry">
      <div className="obs-entry-row" data-current={item.id===page} data-branch={owner===item.id && owner!==page}>
        {link(item)}
        {item.children && <button className="obs-disclose" aria-label={(open?"收起":"展开")+item.name+"子菜单"}
          title={(open?"收起":"展开")+item.name+"子菜单"} aria-expanded={open}
          onClick={()=>setFolded(old=>open?[...old,item.id]:old.filter(id=>id!==item.id))}><RightOutlined/></button>}
        <button className="obs-store" aria-label={(stored?"恢复 ":"归档 ")+item.name} title={(stored?"恢复 ":"归档 ")+item.name}
          onClick={()=>{if(change(item.id,!stored) && !stored) setArchiveOpen(true);}}>
          {stored?<RollbackOutlined/>:<InboxOutlined/>}</button>
      </div>
      {item.children && <div data-open={open} role="group" aria-label={item.name+"子菜单"} className="obs-children">
        {item.children.map(child=><div key={child.id} data-current={child.id===page}>{link(child)}</div>)}</div>}
    </li>;
  }
  const stored=items.filter(item=>archived.includes(item.id));
  return <><div className="obs-sections">{groups.map(group=>{
    const visible=group.items.filter(item=>!archived.includes(item.id));
    return visible.length>0 && <section key={group.name} aria-label={group.name}>
      <h3>{group.name}</h3><ul>{visible.map(item=>entry(item,false))}</ul></section>;
  })}</div>
    <div className="obs-storage"><button className="obs-storage-toggle" aria-label={"下水道（归档） "+stored.length}
      title="下水道（归档）" aria-expanded={archiveOpen} onClick={()=>setArchiveOpen(!archiveOpen)}>
      <InboxOutlined/><span>下水道（归档）</span><small>{stored.length}</small><RightOutlined/></button>
      {archiveOpen && (stored.length?<ul>{stored.map(item=>entry(item,true))}</ul>:<small>暂无归档功能</small>)}</div>
    {error && <small role="alert">{error}</small>}</>;
}
