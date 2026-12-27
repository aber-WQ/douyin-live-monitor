import {useState,useEffect} from 'react';
import {readPreference,writePreference,validFlag} from './preferences.mjs';
export function useSavedFlag(key,initial){
 const [value,setValue]=useState(()=>readPreference(key,initial,validFlag));
 useEffect(()=>{writePreference(key,value);},[key,value]);return [value,setValue];
}
export function useReducedMotion(){
 const [value,setValue]=useState(()=>matchMedia('(prefers-reduced-motion: reduce)').matches);
 useEffect(()=>{const media=matchMedia('(prefers-reduced-motion: reduce)');const change=()=>setValue(media.matches);media.addEventListener('change',change);return()=>media.removeEventListener('change',change);},[]);return value;
}
