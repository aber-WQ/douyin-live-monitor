// Display feedback only: no requests, sampling or gift accounting.
export function growthTransition(previous, sample) {
  const next={...sample};
  const valid=sample.active && sample.epoch!=null && Number.isSafeInteger(sample.value) && sample.value>=0 && Number.isFinite(sample.at);
  if(!valid)return {baseline:null,grew:false,reset:true};
  if(!previous || previous.scope!==sample.scope || previous.epoch!==sample.epoch)
    return {baseline:next,grew:false,reset:true};
  if(sample.at<=previous.at)return {baseline:previous,grew:false,reset:false};
  return {baseline:next,grew:sample.value>previous.value,reset:sample.value<previous.value};
}
