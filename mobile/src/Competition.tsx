import React,{useEffect,useState} from 'react';
import {View,Text,Modal,ScrollView,Pressable} from 'react-native';
import {api} from './api';
import {Card,Btn,Chip,Muted,Metric,HScroll,ErrorBox} from './ui';
import {colors} from './theme';

const title={color:colors.text,fontSize:17,fontWeight:'900' as const};
const center={textAlign:'center' as const};
const row={flexDirection:'row' as const,alignItems:'center' as const,gap:8};
const labels:any={defense:'Obrona pasa',transfer:'Zmiana mistrza',draw:'Remis'};
const format=(v:any)=>v==null?'—':typeof v==='number'?v.toLocaleString('pl-PL',{maximumFractionDigits:2}):String(v);
function Segment({a,b,color,width=1}:{a:{x:number;y:number};b:{x:number;y:number};color:string;width?:number}){
 const dx=b.x-a.x,dy=b.y-a.y,len=Math.hypot(dx,dy);
 return <View pointerEvents="none" style={{position:'absolute',height:width,width:len,left:(a.x+b.x-len)/2,top:(a.y+b.y-width)/2,backgroundColor:color,transform:[{rotate:`${Math.atan2(dy,dx)}rad`}]}}/>;
}
function CompareRadar({a,b}:{a:any;b:any}){
 const [width,setWidth]=useState(280);const aa=a?.player_dna?.axes||[],bb=b?.player_dna?.axes||[];
 const scale=Math.min(1,width/340),point=(i:number,r:number)=>({x:width/2+r*scale*Math.sin(i*Math.PI/3),y:125-r*scale*Math.cos(i*Math.PI/3)});
 if(aa.length!==6||bb.length!==6)return null;
 const values=(axes:any[],key:string)=>axes.find(x=>x.key===key)?.value;
 return <Card><Text style={title}>🧬 Player DNA</Text><View style={{...row,justifyContent:'center'}}><Text style={{color:colors.green,fontWeight:'900'}}>{a.name}</Text><Text style={{color:colors.amber,fontWeight:'900'}}>{b.name}</Text></View><View onLayout={e=>setWidth(Math.max(1,e.nativeEvent.layout.width))} style={{width:'100%',height:250}}>
 {[25,50,75,100].map(r=>aa.map((x:any,i:number)=><Segment key={`${r}-${i}`} a={point(i,r*.78)} b={point((i+1)%6,r*.78)} color="#30455e"/>))}
 {aa.map((x:any,i:number)=><Segment key={`axis-${i}`} a={point(i,0)} b={point(i,78)} color="#30455e"/>)}
 {[{axes:aa,color:colors.green},{axes:bb,color:colors.amber}].map((series,j)=>aa.map((x:any,i:number)=>{const v=values(series.axes,x.key),next=values(series.axes,aa[(i+1)%6].key),p=point(i,(v??0)*.78);return <React.Fragment key={`${j}-${i}`}>{v!=null&&next!=null?<Segment a={p} b={point((i+1)%6,next*.78)} color={series.color} width={2.5}/>:null}{v!=null?<View style={{position:'absolute',left:p.x-3,top:p.y-3,width:6,height:6,borderRadius:3,backgroundColor:series.color}}/>:null}</React.Fragment>}))}
 {aa.map((x:any,i:number)=>{const p=point(i,i===0||i===3?105:120);return <View key={x.key} style={{position:'absolute',left:p.x-47*scale,top:p.y-12,width:94*scale,alignItems:'center'}}><Text style={{color:colors.muted,fontSize:10,...center}}>{x.label}</Text><Text style={{fontWeight:'900',fontSize:12}}><Text style={{color:colors.green}}>{format(x.value)}</Text><Text style={{color:colors.muted}}> / </Text><Text style={{color:colors.amber}}>{format(values(bb,x.key))}</Text></Text></View>})}
 </View></Card>;
}
export function ComparePlayers({profile}:{profile:any}){
 const [open,setOpen]=useState(false),[players,setPlayers]=useState<any[]>([]),[other,setOther]=useState(''),[data,setData]=useState<any>(null),[err,setErr]=useState(''),[group,setGroup]=useState('Wyniki');
 useEffect(()=>{if(!open)return;let live=true;api.playerStats().then(x=>{if(live)setPlayers((x.players||[]).filter((p:any)=>p.player_id!==profile.player_id))}).catch(e=>{if(live)setErr(e.message)});return()=>{live=false}},[open,profile.player_id]);
 useEffect(()=>{setData(null);setErr('');if(!open||!other)return;let live=true;api.compare(profile.player_id,other).then(x=>{if(live)setData(x)}).catch(e=>{if(live)setErr(e.message)});return()=>{live=false}},[open,profile.player_id,other]);
 return <><Btn title="PORÓWNAJ Z GRACZEM" tone="secondary" onPress={()=>{setOther('');setGroup('Wyniki');setOpen(true)}}/>{open?<Modal visible animationType="slide" onRequestClose={()=>setOpen(false)}><View style={{flex:1,paddingTop:38,backgroundColor:colors.bg}}><View style={{...row,justifyContent:'space-between',paddingHorizontal:16,paddingBottom:8}}><Text style={title}>Porównanie graczy</Text><Pressable onPress={()=>setOpen(false)}><Text style={{color:colors.text,fontSize:32}}>×</Text></Pressable></View><ScrollView contentContainerStyle={{padding:15,gap:10,paddingBottom:40}}><Card><Text style={title}>{profile.name} vs</Text><HScroll>{players.map(p=><Chip key={p.player_id} label={p.name} active={other===p.player_id} onPress={()=>{setGroup('Wyniki');setOther(p.player_id)}}/>)}</HScroll></Card>{err?<ErrorBox message={err}/>:null}{data?<><Card><HScroll>{Array.from(new Set<string>((data.rows||[]).map((r:any)=>String(r.group)))).map(g=><Chip key={g} label={g} active={g===group} onPress={()=>setGroup(g)}/>)}</HScroll></Card>{group==='DNA'?<CompareRadar a={data.a} b={data.b}/>:null}<Card key={group}><Text style={title}>{group}</Text><View style={row}><Text style={{color:group==='DNA'?colors.green:colors.text,flex:1,fontWeight:'900'}}>{data.a.name}</Text><View style={{flex:1}}/><Text style={{color:group==='DNA'?colors.amber:colors.text,flex:1,textAlign:'right',fontWeight:'900'}}>{data.b.name}</Text></View>{data.rows.filter((r:any)=>r.group===group).map((r:any)=><View key={r.label} style={{...row,paddingVertical:7,borderTopWidth:1,borderTopColor:colors.border}}><Text style={{color:group==='DNA'?colors.green:r.better==='a'?colors.green:colors.text,flex:1,fontWeight:'800'}}>{format(r.a)}</Text><Text style={{color:colors.muted,fontSize:11,...center,flex:1.6}}>{r.label}</Text><Text style={{color:group==='DNA'?colors.amber:r.better==='b'?colors.green:colors.text,flex:1,textAlign:'right',fontWeight:'800'}}>{format(r.b)}</Text></View>)}</Card></>:other&&!err?<Muted>Ładowanie…</Muted>:null}</ScrollView></View></Modal>:null}</>;
}
function BeltHistory({history}:{history:any[]}){
 const [limit,setLimit]=useState(10);
 if(!history.length)return <Muted>Brak walk o pas.</Muted>;
 return <>{history.slice(0,limit).map(m=><View key={`${m.tournament_id}-${m.match_no}`} style={{paddingVertical:8,borderTopWidth:1,borderTopColor:colors.border,gap:3}}><Muted>{String(m.date||'').slice(0,10)} • {m.event_context||'Mecz'}{!m.duel?` • M${m.match_no}`:''}</Muted><Text style={{color:colors.text,fontWeight:'900'}}>{m.home_name} {m.home_score}:{m.away_score}{m.home_penalties!=null?` (k. ${m.home_penalties}:${m.away_penalties})`:''} {m.away_name}</Text><Text style={{color:m.result==='transfer'?colors.amber:colors.green,fontSize:12,fontWeight:'800'}}>{labels[m.result]}{m.result==='transfer'?` • ${m.holder_before_name||'—'} → ${m.holder_after_name||'—'}`:m.holder_after_name?` • ${m.holder_after_name}`:''}</Text>{!m.duel&&m.home_team&&m.away_team?<Muted>{m.home_team} — {m.away_team}</Muted>:null}</View>)}{history.length>limit?<Btn title="POKAŻ WIĘCEJ" tone="secondary" onPress={()=>setLimit(n=>n+20)}/>:null}</>;
}
export function PlayerBelt({belt}:{belt:any}){
 const [open,setOpen]=useState(false);
 return <Card><Text style={title}>👑 Pas mistrzowski</Text>{belt?.current?<Text style={{color:colors.amber,fontWeight:'900'}}>AKTUALNY MISTRZ • {belt.streak} obron</Text>:null}<View style={{flexDirection:'row',flexWrap:'wrap',gap:8}}><Metric value={belt?.captures??0} label="Zdobycia"/><Metric value={belt?.defenses??0} label="Obrony"/><Metric value={belt?.best_streak??0} label="Rekord serii"/><Metric value={belt?.matches??0} label="Walki o pas"/></View><Btn title={open?'UKRYJ HISTORIĘ':'ZOBACZ HISTORIĘ PASA'} tone="secondary" onPress={()=>setOpen(v=>!v)}/>{open?<BeltHistory history={belt?.history||[]}/>:null}</Card>;
}
export function BeltScreen(){
 const [d,setD]=useState<any>(null),[err,setErr]=useState('');
 useEffect(()=>{let active=true;api.belt().then(x=>{if(active)setD(x)}).catch(e=>{if(active)setErr(e.message)});return()=>{active=false}},[]);
 return <View style={{gap:10}}>{err?<ErrorBox message={err}/>:null}{d?<><Card style={{backgroundColor:'#292411',borderColor:'#80651b',alignItems:'center'}}><Text style={{fontSize:44}}>👑</Text><Muted center>AKTUALNY MISTRZ</Muted><Text style={{color:colors.amber,fontSize:28,fontWeight:'900',...center}}>{d.holder_name||'Brak mistrza'}</Text><Metric value={d.streak||0} label="Aktualna seria obron"/></Card><Card><Text style={title}>Posiadacze pasa</Text>{(Object.values(d.players||{}) as any[]).filter(x=>x.captures||x.defenses).sort((a,b)=>b.defenses-a.defenses||b.captures-a.captures).map((p,i)=><View key={i} style={{...row,justifyContent:'space-between'}}><Text style={{color:colors.text,fontWeight:'800'}}>{p.name}</Text><Muted>{p.captures} zdobycia • {p.defenses} obron • rekord {p.best_streak}</Muted></View>)}</Card><Card><Text style={title}>Historia walk o pas</Text>{d.seed?<Muted>Pierwszy mistrz: {d.seed.name}{d.seed.official_no?` • FIFA Night #${d.seed.official_no}`:''} • {String(d.seed.completed_at||d.seed.created_at||'').slice(0,10)}</Muted>:null}<BeltHistory history={d.history||[]}/></Card></>:!err?<Muted>Ładowanie…</Muted>:null}</View>;
}
