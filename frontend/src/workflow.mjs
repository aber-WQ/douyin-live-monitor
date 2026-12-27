export const endDateInclusive=value=>new Date(Date.parse(value+'T00:00:00Z')-86400000).toISOString().slice(0,10);
export function csvText(headers,records){
 const cell=v=>{let s=v==null?'':String(v);if(typeof v==='string'&&/^[\s]*[=+\-@]/.test(s))s="'"+s;return '"'+s.replaceAll('"','""')+'"';};
 return '\ufeff'+[headers,...records].map(row=>row.map(cell).join(',')).join('\r\n');
}
export function downloadCsv(name,headers,records){
 downloadFile(name,new Blob([csvText(headers,records)],{type:'text/csv;charset=utf-8'}));
}
export function downloadFile(name,file){
 const url=URL.createObjectURL(file);
 const a=document.createElement('a');a.href=url;a.download=name;a.click();setTimeout(()=>URL.revokeObjectURL(url),1000);
}
