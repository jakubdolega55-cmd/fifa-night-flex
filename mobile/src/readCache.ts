// In-memory cache of public statistical reads. A short-lived snapshot permits
// displaying the previous successful read while a fresh request is in flight.
const TTL_MS=10_000;
const SNAPSHOT_MS=120_000;
const MAX_ENTRIES=40;
type Entry={promise:Promise<unknown>;expires:number};
type Snapshot={value:unknown;expires:number};
const entries=new Map<string,Entry>();
const snapshots=new Map<string,Snapshot>();
let generation=0, writes=0;
export function clearReadCache(){generation++;entries.clear();snapshots.clear();}
export function beginWrite(){writes++;clearReadCache();}
export function endWrite(){writes=Math.max(0,writes-1);clearReadCache();}
export function peekRead<T>(key:string):T|undefined{
  if(writes)return undefined;
  const s=snapshots.get(key);
  if(!s)return undefined;
  if(s.expires<=Date.now()){snapshots.delete(key);return undefined;}
  return s.value as T;
}
export function cachedRead<T>(key:string,fetcher:()=>Promise<T>,ttl=TTL_MS):Promise<T>{
  if(writes)return fetcher();
  const now=Date.now();
  for(const [k,v] of entries)if(v.expires<=now)entries.delete(k);
  for(const [k,v] of snapshots)if(v.expires<=now)snapshots.delete(k);
  const existing=entries.get(key);if(existing)return existing.promise as Promise<T>;
  const epoch=generation;
  const entry:Entry={promise:Promise.resolve().then(fetcher),expires:Infinity};
  entries.set(key,entry);
  while(entries.size>MAX_ENTRIES)entries.delete(entries.keys().next().value!);
  entry.promise.then(value=>{
    if(generation===epoch&&entries.get(key)===entry){
      entry.expires=Date.now()+ttl;
      snapshots.delete(key);snapshots.set(key,{value,expires:Date.now()+SNAPSHOT_MS});
      while(snapshots.size>MAX_ENTRIES)snapshots.delete(snapshots.keys().next().value!);
    }
  },()=>{if(entries.get(key)===entry)entries.delete(key);});
  return entry.promise as Promise<T>;
}
