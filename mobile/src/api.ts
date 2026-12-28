import {Platform} from 'react-native';
import {File as ExpoFile} from 'expo-file-system';
import {fetch as expoFetch} from 'expo/fetch';
import {deleteStoredItem,getStoredItem,setStoredItem} from './storage';
import {LiveResponse, SetupResponse} from './types';
import {cachedRead,peekRead,clearReadCache,beginWrite,endWrite} from './readCache';
export {clearReadCache};

const TOKEN_KEY = 'fifa-night-controller-token-v1';
const rawBaseUrl = process.env.EXPO_PUBLIC_API_URL ?? (Platform.OS==='web' ? 'https://fifa-night-api.onrender.com' : '');
export const API_URL = rawBaseUrl.replace(/\/$/, '');

async function tokenHeader(): Promise<Record<string,string>> {
  const token = await getStoredItem(TOKEN_KEY);
  return token ? {Authorization:`Bearer ${token}`} : {};
}

// These GET handlers expose identical public data to both controller and viewer.
// No financial settlement, LIVE, Gala, configuration or auth data is snapshotted.
function publicStatsPath(path:string):boolean {
  return /^\/api\/v1\/(stats\/(players|badges|records|teams|scorers|belt|compare\/[^/]+\/[^/]+)|players\/[^/]+|awards-season\/\d+|awards-seasons|milestones)$/.test(path);
}
const publicKey=(path:string)=>`${API_URL}:public:${path}`;
export function peekStats<T=any>(path:string):T|undefined {
  return publicStatsPath(path)?peekRead<T>(publicKey(path)):undefined;
}

async function jsonRequest<T>(path:string, init:RequestInit={}):Promise<T> {
  if (!API_URL) throw new Error('Brak EXPO_PUBLIC_API_URL. Uzupełnij adres API.');
  const method=(init.method||'GET').toUpperCase(), write=method!=='GET';
  if(write)beginWrite();
  try {
    const auth = await tokenHeader();
    const headers:Record<string,string> = {'Content-Type':'application/json', ...auth, ...((init.headers as Record<string,string>) ?? {})};
    const run=async()=>{
      // Reads and controller/Gala operations must never leave the screen waiting
      // indefinitely. Do not retry a write automatically: it may have committed.
      const bounded=!write||path.startsWith('/api/v1/auth/')||path.startsWith('/api/v1/gala');
      const ctrl=bounded&&!init.signal?new AbortController():null;
      const timer=ctrl?setTimeout(()=>ctrl.abort(),60_000):null;
      try{
        const r=await fetch(`${API_URL}${path}`, {...init,headers,signal:ctrl?.signal??init.signal});
        let data:any=null;
        try{data=await r.json();}catch(e){if(ctrl?.signal.aborted)throw e;}
        if(!r.ok)throw Object.assign(new Error(data?.detail??`Błąd API (${r.status})`),{status:r.status});
        return data as T;
      }catch(e){
        if(ctrl?.signal.aborted)throw new Error(write?'Serwer nie potwierdził operacji w ciągu 60 s. Odśwież stan przed kolejną próbą.':'Brak odpowiedzi API przez 60 s. Spróbuj ponownie.');
        throw e;
      }finally{if(timer!==null)clearTimeout(timer);}
    };
    // Only public read-only aggregates. History, finance/settlement, LIVE, Gala
    // and auth remain uncached, as do all writes and match/AI operations.
    const cacheable=!write&&publicStatsPath(path);
    // Season navigation must always revalidate the Gala gate, but concurrent reads can share one request.
    return await (cacheable?cachedRead(publicKey(path),run,path==='/api/v1/awards-seasons'?0:undefined):run());
  }finally{if(write)endWrite();}
}

async function formRequest<T>(path:string, form:FormData):Promise<T> {
  if (!API_URL) throw new Error('Brak EXPO_PUBLIC_API_URL.');
  const auth = await tokenHeader();
  // Expo SDK 57 / RN 0.86 no longer accepts the legacy React Native
  // FormData part shape { uri, name, type }. Native uploads must use a real
  // Blob-compatible expo-file-system File and expo/fetch.
  const r = Platform.OS==='web'
    ? await fetch(`${API_URL}${path}`, {method:'POST', headers:auth, body:form})
    : await expoFetch(`${API_URL}${path}`, {method:'POST', headers:auth, body:form});
  let data:any = null;
  try { data = await r.json(); } catch {}
  if (!r.ok) throw new Error(data?.detail ?? `Błąd API (${r.status})`);
  return data as T;
}

export const api = {
  health:()=>jsonRequest<any>('/api/v1/health'),
  live:()=>jsonRequest<LiveResponse>('/api/v1/live'),
  setupOptions:()=>jsonRequest<any>('/api/v1/config'),
  setup:(tid:string)=>jsonRequest<SetupResponse>(`/api/v1/tournaments/${encodeURIComponent(tid)}/setup`),

  // The screen uses a friendly payload; normalize it here to the API contract.
  createTournament:(payload:any)=>jsonRequest<any>('/api/v1/tournaments',{
    method:'POST',
    body:JSON.stringify(payload?.players ? {
      player_names: payload.players.map((p:any)=>String(p.name||'')),
      player_count: Number(payload.player_count),
      format_key: String(payload.format_key||''),
      game_version: String(payload.game_version||'FC27'),
      is_test: Boolean(payload.is_test),
      stake_per_player: Number(payload.stake_per_player||0),
      cash_flags: payload.players.map((p:any)=>Boolean(p.cash)),
    } : payload),
  }),
  createDuel:(payload:any)=>jsonRequest<any>('/api/v1/duels',{
    method:'POST',
    body:JSON.stringify(payload?.player1 !== undefined ? {
      player_names:[String(payload.player1||''),String(payload.player2||'')],
      team_names:[String(payload.team1||''),String(payload.team2||'')],
      game_version:String(payload.game_version||'FC27'),
      stake_per_player:Number(payload.stake_per_player||0),
      cash_flags:[Boolean(payload.cash1),Boolean(payload.cash2)],
      two_leg:Boolean(payload.two_leg),
    } : payload),
  }),

  draftReveal:(tid:string)=>jsonRequest<SetupResponse>(`/api/v1/tournaments/${tid}/draft/reveal`,{method:'POST'}),
  draftReroll:(tid:string)=>jsonRequest<SetupResponse>(`/api/v1/tournaments/${tid}/draft/reroll`,{method:'POST'}),
  draftConfirm:(tid:string)=>jsonRequest<SetupResponse>(`/api/v1/tournaments/${tid}/draft/confirm`,{method:'POST'}),
  draftPick:(tid:string,payload:any)=>jsonRequest<SetupResponse>(`/api/v1/tournaments/${tid}/draft/pick`,{method:'POST',body:JSON.stringify(payload)}),
  teamReveal:(tid:string)=>jsonRequest<any>(`/api/v1/tournaments/${tid}/teams/reveal`,{method:'POST'}),
  wildcard:(tid:string,payload:any)=>jsonRequest<any>(`/api/v1/tournaments/${tid}/wildcard/confirm`,{method:'POST',body:JSON.stringify(payload)}),
  realHelper:(tid:string,player_id:string)=>jsonRequest<any>(`/api/v1/tournaments/${tid}/real-helper`,{method:'POST',body:JSON.stringify({player_id})}),
  structureStart:(tid:string)=>jsonRequest<SetupResponse>(`/api/v1/tournaments/${tid}/teams/finish`,{method:'POST'}),
  structureReveal:(tid:string)=>jsonRequest<SetupResponse>(`/api/v1/tournaments/${tid}/structure/reveal`,{method:'POST'}),
  structureReroll:(tid:string)=>jsonRequest<SetupResponse>(`/api/v1/tournaments/${tid}/structure/reroll`,{method:'POST'}),
  structureConfirm:(tid:string)=>jsonRequest<LiveResponse>(`/api/v1/tournaments/${tid}/structure/confirm`,{method:'POST'}),
  specialReveal:(tid:string,kind:string)=>jsonRequest<any>(`/api/v1/tournaments/${tid}/special/${encodeURIComponent(kind)}/reveal`,{method:'POST'}),
  specialAck:(tid:string,kind:string)=>jsonRequest<LiveResponse>(`/api/v1/tournaments/${tid}/special/${encodeURIComponent(kind)}/ack`,{method:'POST'}),

  scorerOptions:(tid:string,no:number)=>jsonRequest<any>(`/api/v1/tournaments/${tid}/matches/${no}/scorer-options`),
  addScorer:(tid:string,no:number,side:'home'|'away',name:string)=>jsonRequest<any>(`/api/v1/tournaments/${tid}/matches/${no}/scorers`,{method:'POST',body:JSON.stringify({side,name})}),
  saveResult:(tid:string,no:number,payload:any)=>jsonRequest<LiveResponse>(`/api/v1/tournaments/${tid}/matches/${no}/result`,{method:'POST',body:JSON.stringify(payload)}),
  undo:(tid:string)=>jsonRequest<any>(`/api/v1/tournaments/${tid}/undo-last`,{method:'POST'}),
  defer:(tid:string,no:number)=>jsonRequest<LiveResponse>(`/api/v1/tournaments/${tid}/matches/${no}/defer`,{method:'POST'}),
  skip:(tid:string,no:number)=>jsonRequest<LiveResponse>(`/api/v1/tournaments/${tid}/matches/${no}/skip`,{method:'POST'}),
  forfeit:(tid:string,no:number,payload:{forfeiting_player_id:string})=>jsonRequest<LiveResponse>(`/api/v1/tournaments/${tid}/matches/${no}/forfeit`,{method:'POST',body:JSON.stringify(payload)}),
  setMode:(tid:string,is_test:boolean)=>jsonRequest<LiveResponse>(`/api/v1/tournaments/${tid}/test-mode`,{method:'POST',body:JSON.stringify({is_test})}),
  reset:(tid:string)=>jsonRequest<LiveResponse>(`/api/v1/tournaments/${tid}/reset`,{method:'POST'}),
  abandon:(tid:string)=>jsonRequest<any>(`/api/v1/tournaments/${tid}/abandon`,{method:'POST'}),
  startNew:(tid:string)=>jsonRequest<LiveResponse>(`/api/v1/tournaments/${tid}/new`,{method:'POST'}),

  scanMatch:async(tid:string,no:number,images:Array<{uri:string;file?:any;fileName?:string|null;mimeType?:string|null}>,historical=false)=>{
    const form = new FormData();
    if(Platform.OS==='web'){
      for(let i=0;i<images.length;i++){
        const image=images[i];
        if(!image?.uri)continue;
        if(image.file){
          form.append('images',image.file, image.fileName || `ea-fc-${i+1}.jpg`);
        }else{
          const response=await fetch(image.uri);
          const blob=await response.blob();
          form.append('images',blob as any,image.fileName || `ea-fc-${i+1}.jpg`);
        }
      }
    }else{
      // Do not append the old {uri,name,type} object here. With Expo SDK 57
      // it throws "Unsupported FormDataPart implementation" on Android/iOS.
      // ExpoFile implements Blob and is the supported native multipart part.
      for(const image of images){
        if(!image?.uri)continue;
        form.append('images',new ExpoFile(image.uri) as any);
      }
    }
    return formRequest<any>(`/api/v1/tournaments/${tid}/matches/${no}/scan-preview${historical?'?historical=true':''}`,form);
  },

  eventsIntegrity:()=>jsonRequest<any>('/api/v1/events-integrity'),
  eventsEdit:(tid:string,no:number)=>jsonRequest<any>(`/api/v1/tournaments/${encodeURIComponent(tid)}/matches/${no}/events-edit`),
  saveEventsEdit:(tid:string,no:number,payload:any)=>jsonRequest<any>(`/api/v1/tournaments/${encodeURIComponent(tid)}/matches/${no}/events-edit`,{method:'PUT',body:JSON.stringify(payload)}),
  belt:()=>jsonRequest<any>('/api/v1/stats/belt'),
  compare:(a:string,b:string)=>jsonRequest<any>(`/api/v1/stats/compare/${encodeURIComponent(a)}/${encodeURIComponent(b)}`),
  playerStats:()=>jsonRequest<any>('/api/v1/stats/players'),
  badgeStats:()=>jsonRequest<any>('/api/v1/stats/badges'),
  records:()=>jsonRequest<any>('/api/v1/stats/records'),
  teamStats:()=>jsonRequest<any>('/api/v1/stats/teams'),
  scorerStats:()=>jsonRequest<any>('/api/v1/stats/scorers'),
  player:(id:string)=>jsonRequest<any>(`/api/v1/players/${encodeURIComponent(id)}`),
  history:(includeTests=false)=>jsonRequest<any>(`/api/v1/history?include_tests=${includeTests?'true':'false'}`),
  historyDetail:(id:string)=>jsonRequest<any>(`/api/v1/history/${encodeURIComponent(id)}`),
  deleteHistory:(id:string)=>jsonRequest<any>(`/api/v1/history/${encodeURIComponent(id)}`,{method:'DELETE'}),
  finance:()=>jsonRequest<any>('/api/v1/finance/tournaments'),
  settlement:(ids:string[])=>jsonRequest<any>('/api/v1/finance/settlement',{method:'POST',body:JSON.stringify({tournament_ids:ids})}),
  markSettled:(ids:string[],settled=true)=>jsonRequest<any>('/api/v1/finance/settled',{method:'POST',body:JSON.stringify({tournament_ids:ids,settled})}),
  awards:(year:number)=>jsonRequest<any>(`/api/v1/awards/${year}`),
  awardsSeasons:()=>jsonRequest<any>('/api/v1/awards-seasons'),
  awardsSeason:(seasonNo:number)=>jsonRequest<any>(`/api/v1/awards-season/${seasonNo}`),
  gala:(year:number)=>jsonRequest<any>(`/api/v1/gala/${year}`),
  galaSeason:(seasonNo:number)=>jsonRequest<any>(`/api/v1/gala-season/${seasonNo}`),
  galaStart:(year:number)=>jsonRequest<any>(`/api/v1/gala/${year}/start`,{method:'POST'}),
  galaNext:(year:number)=>jsonRequest<any>(`/api/v1/gala/${year}/next`,{method:'POST'}),
  galaReplay:(year:number)=>jsonRequest<any>(`/api/v1/gala/${year}/replay`,{method:'POST'}),
  galaReset:(year:number)=>jsonRequest<any>(`/api/v1/gala/${year}/reset`,{method:'POST'}),
  galaSeasonWrapped:(seasonNo:number)=>jsonRequest<any>(`/api/v1/gala-season/${seasonNo}/wrapped`,{method:'POST'}),
  galaSeasonStart:(seasonNo:number)=>jsonRequest<any>(`/api/v1/gala-season/${seasonNo}/start`,{method:'POST'}),
  galaSeasonNext:(seasonNo:number)=>jsonRequest<any>(`/api/v1/gala-season/${seasonNo}/next`,{method:'POST'}),
  galaSeasonReplay:(seasonNo:number)=>jsonRequest<any>(`/api/v1/gala-season/${seasonNo}/replay`,{method:'POST'}),
  galaSeasonReset:(seasonNo:number)=>jsonRequest<any>(`/api/v1/gala-season/${seasonNo}/reset`,{method:'POST'}),
  milestones:()=>jsonRequest<any>('/api/v1/milestones'),

  login:async(password:string)=>{
    const d=await jsonRequest<{token:string}>('/api/v1/auth/controller',{method:'POST',body:JSON.stringify({password})});
    await setStoredItem(TOKEN_KEY,d.token);
    return d;
  },
  me:()=>jsonRequest<any>('/api/v1/auth/me'),
  setTeamMode:(team_mode:string)=>jsonRequest<any>('/api/v1/settings/team-mode',{method:'POST',body:JSON.stringify({team_mode})}),
  setFc27RealBan:(enabled:boolean)=>jsonRequest<any>('/api/v1/settings/fc27-real-ban',{method:'POST',body:JSON.stringify({enabled})}),
  logout:async()=>{clearReadCache();return deleteStoredItem(TOKEN_KEY);},
  hasToken:async()=>Boolean(await getStoredItem(TOKEN_KEY)),
  token:()=>getStoredItem(TOKEN_KEY),
};

export async function authHeaders(){return tokenHeader();}
