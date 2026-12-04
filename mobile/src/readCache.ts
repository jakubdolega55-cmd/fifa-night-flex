// Short-lived in-memory cache for read-only statistical screens. Never caches LIVE,
// Gala, controller mutations or AI uploads. Invalidation fences off older requests.
const TTL_MS=10_000;
const MAX_ENTRIES=40;
type Entry={promise:Promise<unknown>;expires:number};
const entries=new Map<string,Entry>();
let generation=0, writes=0;
export function clearReadCache(){generation++;entries.clear();}
export function beginWrite(){writes++;clearReadCache();}
export function endWrite(){writes=Math.max(0,writes-1);clearReadCache();}
export function cachedRead<T>(key:string,fetcher:()=>Promise<T>):Promise<T>{
  if(writes)return fetcher();
  const now=Date.now();
  for(const [k,v] of entries)if(v.expires<=now)entries.delete(k);
  const existing=entries.get(key);if(existing)return existing.promise as Promise<T>;
  const epoch=generation;
  const entry:Entry={promise:Promise.resolve().then(fetcher),expires:Infinity};
  entries.set(key,entry);
  while(entries.size>MAX_ENTRIES)entries.delete(entries.keys().next().value!);
  entry.promise.then(()=>{
    if(generation===epoch&&entries.get(key)===entry)entry.expires=Date.now()+TTL_MS;
  },()=>{if(entries.get(key)===entry)entries.delete(key);});
  return entry.promise as Promise<T>;
}
