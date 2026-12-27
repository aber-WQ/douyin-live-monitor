// Chart labels are rendered on canvas and cannot inherit the desktop CSS.
export const ink = '#172944';
export const muted = '#5b6d86';
export const primary = '#285beb';
export const positive = '#007a68';
export const negative = '#c02d57';
export const accent = '#b4500d';
export const palette = [primary, accent, positive, '#843cc5', negative, '#096a9b', '#657110', '#314264'];
export const chartText = {fontFamily:'"Segoe UI", "Microsoft YaHei UI", "Microsoft YaHei", sans-serif',color:ink};
export const axisLine = {lineStyle:{color:'#bbcadd'}};
export const splitLine = {lineStyle:{color:'#dfe6ef',type:'dashed'}};

export function tooltipOptions(fontSize = 13){
  return {
    confine:true,backgroundColor:'#fff',borderColor:'#d0dbea',padding:[8,11],
    textStyle:{color:ink,fontSize},
    axisPointer:{lineStyle:{color:'#647994',type:'dashed'}},
    extraCssText:'max-width:calc(100% - 10px);white-space:normal;overflow-wrap:anywhere;box-shadow:0 4px 18px rgba(23,41,68,.14);border-radius:8px;font-variant-numeric:tabular-nums;'
  };
}

export function sliderOptions(){
  return {
    type:'slider',backgroundColor:'#f5f7fb',borderColor:'#d1dcec',
    fillerColor:'rgba(40,91,235,.12)',handleStyle:{color:'#fff',borderColor:primary},
    moveHandleStyle:{color:'#8ea6d8'},textStyle:{color:muted},
    dataBackground:{lineStyle:{color:'#8097b7'},areaStyle:{color:'#dde5f2'}},
    selectedDataBackground:{lineStyle:{color:primary},areaStyle:{color:'#b0c8ff'}}
  };
}
