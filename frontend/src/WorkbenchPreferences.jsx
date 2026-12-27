import React,{useCallback,useEffect,useRef,useState} from 'react';
import {readPreference,validFlag,validSelection} from './preferences.mjs';
import {COLUMNS,COLUMN_GROUPS,LAYOUT_KEY,clamp,tagsFor,workbenchLayout,initialWorkspace} from './workbench.mjs';
import {moveItem} from './monitoring.mjs';

function previousLayout() {
  const saved=readPreference(LAYOUT_KEY,null,value=>value&&typeof value==='object'&&!Array.isArray(value));
  const chartSelection=readPreference('chart-streamers',undefined,validSelection);
  const compact=readPreference('compact-layout',undefined,validFlag);
  const folded=readPreference('chart-collapsed',undefined,validFlag);
  return {layout:workbenchLayout({...(saved||initialWorkspace(window.innerWidth)),chartSelection:saved?.chartSelection??chartSelection,compact:saved?.compact??compact},folded??false),
    migrate:Boolean(saved)||chartSelection!==undefined||compact!==undefined||folded!==undefined};
}

export function useWorkbenchLayout(server,api,notify) {
  const [legacy]=useState(previousLayout);
  const [layout,setLayout]=useState(legacy.layout);
  const [customLayout,setCustomLayout]=useState(legacy.migrate);
  const current=useRef(legacy.layout);
  const sync=useRef({revision:null,draft:null,inFlight:null,timer:null,writer:null,sequence:0});
  const show=useCallback(next=>{current.current=next;setLayout(next);},[]);
  const send=useCallback(async draft=>{
    const state=sync.current;
    state.writer??=crypto.randomUUID().replaceAll('-','');
    const result=await api('/api/workbench-layout','PUT',{revision:state.revision,layout:draft.layout,
      writer:state.writer,sequence:draft.sequence},{keepalive:true});
    if(result.revision<state.revision)return;
    state.revision=result.revision;
    if(state.draft!==draft)return;
    state.draft=null;
    if(!result.saved){
      show(workbenchLayout(result.layout));
      notify('工作台布局已由另一窗口更新，请重新应用本次调整');
    }
  },[api,notify,show]);
  const save=useCallback(async function flush() {
    const state=sync.current;
    clearTimeout(state.timer);
    if(state.revision===null||!state.draft||state.inFlight)return;
    const draft=state.draft;
    state.inFlight=draft;
    let succeeded=false;
    try {
      await send(draft);
      succeeded=true;
    }catch{notify('工作台布局暂未保存，恢复连接后会重试');}
    finally{
      state.inFlight=null;
      if(state.draft&&(succeeded||state.draft!==draft))state.timer=setTimeout(flush,450);
    }
  },[send,notify]);
  useEffect(()=>{
    if(!server||!Number.isSafeInteger(server.revision))return;
    const state=sync.current;
    if(state.inFlight)return;
    if(server.revision!==state.revision){
      const first=state.revision===null;
      state.revision=server.revision;
      if(server.layout||!first){
        state.draft=null;
        show(workbenchLayout(server.layout));
        if(server.layout)setCustomLayout(true);
      }else if(legacy.migrate&&!state.draft){
        state.draft={layout:legacy.layout,sequence:++state.sequence};
      }
    }
    if(state.draft){clearTimeout(state.timer);state.timer=setTimeout(save,450);}
  },[server,legacy,save,show]);
  useEffect(()=>{
    const flushOnClose=()=>{
      const state=sync.current;
      clearTimeout(state.timer);
      if(!state.draft||state.revision===null)return;
      if(state.inFlight){
        if(state.draft!==state.inFlight)void send(state.draft).catch(()=>{});
      }else void save();
    };
    window.addEventListener('pagehide',flushOnClose);
    return()=>{clearTimeout(sync.current.timer);window.removeEventListener('pagehide',flushOnClose);};
  },[save,send]);
  const update=useCallback(changes=>{
    const old=current.current;
    const patch=typeof changes==='function'?changes(old):changes;
    if(Object.entries(patch).every(([key,value])=>old[key]===value))return;
    const next={...old,...patch};
    const state=sync.current;
    state.draft={layout:next,sequence:++state.sequence};
    setCustomLayout(true);
    show(next);
    clearTimeout(state.timer);
    if(state.revision!==null)state.timer=setTimeout(save,450);
  },[show,save]);
  const reset=useCallback(()=>update(workbenchLayout(initialWorkspace(window.innerWidth))),[update]);
  return {layout,update,reset,customLayout};
}



export function ResizeGrip({label,axis='y',value,min,max,onChange,measure,scale=1,subtle=false}) {
  const drag=useRef(null);
  const coordinate=event=>axis==='x'?event.clientX:event.clientY;
  return <button type="button" className={`workbench-grip grip-${axis}${subtle?' subtle':''}`}
    aria-label={label} title={`${label}，也可用方向键调整`}
    onPointerDown={event=>{
      if(event.button!==0)return;
      drag.current={position:coordinate(event),value:measure?measure(event.currentTarget):value};
      event.currentTarget.setPointerCapture(event.pointerId);
    }}
    onPointerMove={event=>{
      if(drag.current)onChange(clamp(Math.round(drag.current.value+(coordinate(event)-drag.current.position)*scale),min,max));
    }}
    onLostPointerCapture={()=>{drag.current=null;}}
    onKeyDown={event=>{
      const direction=(axis==='x'?{ArrowLeft:-1,ArrowRight:1}:{ArrowUp:-1,ArrowDown:1})[event.key];
      if(!direction)return;
      event.preventDefault();
      onChange(clamp((measure?measure(event.currentTarget):value)+direction*(scale===1?16:2),min,max));
    }}><span aria-hidden="true"/></button>;
}

export function ColumnDialog({Modal,layout,update,reset,onClose}) {
  const visible=new Set(layout.columns);
  function toggle(key) {
    update(old=>({columns:old.columns.includes(key)?old.columns.filter(id=>id!==key):[...old.columns,key]}));
  }
  function move(key,offset) {
    update(old=>{
      const shown=old.order.filter(id=>old.columns.includes(id));
      const target=shown[shown.indexOf(key)+offset];
      return target?{order:moveItem(old.order,key,target)}:{};
    });
  }
  const shown=layout.order.filter(key=>visible.has(key));
  return <Modal title="工作台布局" className="workbench-dialog" onClose={onClose}>
    <div className="column-settings">
      <div className="column-categories">
        {Object.entries(COLUMN_GROUPS).map(([group,title])=><fieldset key={group}><legend>{title}</legend>
          {Object.entries(COLUMNS).filter(([,col])=>col.group===group).map(([key,col])=><label key={key}>
            <input type="checkbox" checked={visible.has(key)} onChange={()=>toggle(key)}/>{col.label}
          </label>)}
        </fieldset>)}
      </div>
      <section className="column-order"><h3>当前列顺序</h3>
          <p>主播与操作固定。窄屏优先显示排序列和核心指标，其余在主播下方分行。</p>
          <button type="button" className="text-button reset-widths" onClick={()=>update({widths:{}})}>仅恢复默认列宽</button>
        {shown.map((key,index)=><div key={key}><span>{COLUMNS[key].label}</span>
          <button title="上移" aria-label={`上移${COLUMNS[key].label}`} disabled={index===0} onClick={()=>move(key,-1)}>↑</button>
          <button title="下移" aria-label={`下移${COLUMNS[key].label}`} disabled={index===shown.length-1} onClick={()=>move(key,1)}>↓</button>
        </div>)}
      </section>
    </div>
    <div className="modal-actions"><button className="secondary" onClick={reset}>恢复默认布局</button><button className="primary" onClick={onClose}>完成</button></div>
  </Modal>;
}

export function GroupsDialog({Modal,groups,api,onChanged,onClose}) {
  const [name,setName]=useState(''),[active,setActive]=useState(groups[0]||''),[replacement,setReplacement]=useState('');
  const [busy,setBusy]=useState(false),[error,setError]=useState('');
  const current=groups.includes(active)?active:'';
  async function change(action) {
    const selected=action==='create'?name.trim():current;
    if(!selected)return;
    setBusy(true);setError('');
    try{
      await api('/api/monitor-groups','POST',{action,name:selected,replacement});
      if(action==='create'){setActive(selected);setName('');}
      if(action==='rename'){setActive(replacement.trim());setReplacement('');}
      if(action==='delete'){setActive('');setReplacement('');}
      onChanged(action,selected,replacement.trim());
    }catch(e){setError(e.message);}finally{setBusy(false);}
  }
  return <Modal title="主播分组" onClose={onClose}>
    <div className="workbench-form">
      <form onSubmit={event=>{event.preventDefault();change('create');}}>
        <label>新分组名称<input value={name} onChange={event=>setName(event.target.value)} maxLength={40}/></label>
        <button className="primary" disabled={busy||!name.trim()}>新建分组</button>
      </form>
      <form onSubmit={event=>{event.preventDefault();change('rename');}}>
        <label>现有分组<select value={current} onChange={event=>{setActive(event.target.value);setReplacement('');}}>
          <option value="">选择分组</option>{groups.map(group=><option key={group}>{group}</option>)}
        </select></label>
        <label>分组新名称<input value={replacement} onChange={event=>setReplacement(event.target.value)} maxLength={40} disabled={!current}/></label>
        <div className="modal-actions"><button type="button" className="secondary" disabled={busy||!current}
          onClick={()=>{if(window.confirm(`删除「${current}」分组？组内主播将转为未分组。`))change('delete');}}>删除分组</button>
          <button className="primary" disabled={busy||!current||!replacement.trim()}>重命名</button></div>
      </form>
      {error&&<p className="form-error" role="alert">{error}</p>}
    </div>
  </Modal>;
}

export function OrganizationDialog({Modal,row,groups,api,onClose,notify,children}) {
  const [group,setGroup]=useState(row.group_name||''),[favorite,setFavorite]=useState(Boolean(row.favorite));
  const [note,setNote]=useState(row.note||''),[tags,setTags]=useState(tagsFor(row).join('，'));
  const [busy,setBusy]=useState(false),[error,setError]=useState('');
  const parsed=[...new Set(tags.split(/[,，\n]/).map(tag=>tag.trim()).filter(Boolean))];
  const invalid=parsed.length>12||parsed.some(tag=>tag.length>24);
  async function save(event) {
    event.preventDefault();if(invalid||busy)return;
    setBusy(true);setError('');
    try{
      await api(`/api/streamers/${row.id}/organization`,'PATCH',{group_name:group,favorite,note,tags:parsed});
      notify('已保存主播资料');onClose();
    }catch(e){setError(e.message);}finally{setBusy(false);}
  }
  return <Modal title={`管理${row.nickname}`} onClose={onClose}>
    <form className="workbench-form" onSubmit={save}>
      <label>主播分组<select aria-label="主播分组" value={group} onChange={event=>setGroup(event.target.value)}>
        <option value="">未分组</option>{groups.includes(group)||!group?null:<option>{group}</option>}
        {groups.map(name=><option key={name}>{name}</option>)}
      </select></label>
      <label className="inline-check"><input type="checkbox" checked={favorite} onChange={event=>setFavorite(event.target.checked)}/>收藏主播</label>
      <label>主播标签<input value={tags} maxLength={300} onChange={event=>setTags(event.target.value)} placeholder="使用逗号分隔多个标签"/></label>
      <label>主播备注<textarea value={note} maxLength={240} rows={3} onChange={event=>setNote(event.target.value)}/></label>
      {invalid&&<p className="form-error">最多 12 个标签，每个最多 24 字。</p>}
      {error&&<p className="form-error" role="alert">{error}</p>}
      {children}
      <div className="modal-actions"><button className="primary" disabled={busy||invalid}>保存主播资料</button></div>
    </form>
  </Modal>;
}
