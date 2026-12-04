import {useEffect,useState} from 'react';
import {peekStats} from './api';

// State is bound to the exact path so switching season/player never paints
// another player's or season's cached data, even before React runs effects.
export function useStatsRead(path:string|null, load:()=>Promise<any>, revision=0) {
  const [state,setState]=useState<{path:string|null;revision:number;data:any;error:string;pending:boolean}>(()=>({path,revision,data:path?peekStats(path):undefined,error:'',pending:!!path}));
  useEffect(()=>{
    let alive=true;
    if(!path){setState({path,revision,data:undefined,error:'',pending:false});return;}
    setState({path,revision,data:peekStats(path),error:'',pending:true});
    load().then(data=>{if(alive)setState({path,revision,data,error:'',pending:false});},e=>{
      if(alive)setState(old=>({path,revision,data:old.path===path&&old.revision===revision?old.data:undefined,error:e?.message||String(e),pending:false}));
    });
    return()=>{alive=false};
    // Each path is a stable endpoint including its arguments; load identity is
    // deliberately not a dependency (inline callbacks are recreated by React).
  },[path,revision]);
  return state.path===path&&state.revision===revision?state:{path,revision,data:path?peekStats(path):undefined,error:'',pending:!!path};
}
