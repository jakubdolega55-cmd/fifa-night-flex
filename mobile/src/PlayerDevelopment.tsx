import React,{useMemo,useState,useEffect,useRef} from 'react';
import {Modal,Pressable,ScrollView,StyleSheet,Text,View} from 'react-native';
import {colors} from './theme';
import {Card,Chip,HScroll,Muted,Pill} from './ui';

export type CareerRow={tournament_id:string;official_no:number;status:string;date:string;format_key:string;game_version:string;player_count:number;team:string;place:number|null;matches:number;w:number;d:number;l:number;gf:number;ga:number;win_pct:number|null;goals_per_match:number|null;xg_per_match:number|null;elo?:number|null};
const metrics=[{key:'win_pct',name:'Wygrane %',digits:1,suffix:'%'},{key:'goals_per_match',name:'Gole / mecz',digits:2,suffix:''},{key:'xg_per_match',name:'xG / mecz',digits:2,suffix:''},{key:'place',name:'Miejsce',digits:0,suffix:'.'},{key:'elo',name:'ELO',digits:0,suffix:''}] as const;
const dateLabel=(v:string)=>{const a=String(v||'').slice(0,10).split('-');return a.length===3?`${a[2]}.${a[1]}.${a[0]}`:'—'};
const valueLabel=(v:number|null,digits:number,suffix:string)=>v==null?'—':`${v.toFixed(digits).replace('.',',')}${suffix}`;

export function PlayerDevelopment({history}:{history:CareerRow[]}){
 const [metric,setMetric]=useState(0),[limit,setLimit]=useState(5),[selected,setSelected]=useState<string|null>(null),[width,setWidth]=useState(280);
 const scroll=useRef<ScrollView>(null);
 const chronological=useMemo(()=>[...history].reverse(),[history]);
 const rows=limit?chronological.slice(-limit):chronological;
 const m=metrics[metric]??metrics[0],placement=m.key==='place';
 const values=rows.map(r=>{const v=r[m.key];return typeof v==='number'&&Number.isFinite(v)?v:null});
 const last=rows[rows.length-1],chosen=rows.find(r=>r.tournament_id===selected)||last;
 const chosenIndex=rows.findIndex(r=>r.tournament_id===chosen?.tournament_id);
 const chosenValue=chosenIndex<0?null:(values[chosenIndex]??null);
 const finite=values.filter((v):v is number=>v!==null);
 const min=placement?1:m.key==='elo'?Math.floor((Math.min(1000,...finite)-20)/20)*20:0;
 const max=placement?Math.max(2,...rows.map(r=>r.player_count||1),...finite):m.key==='win_pct'?100:m.key==='elo'?Math.ceil((Math.max(1000,...finite)+20)/20)*20:Math.max(1,Math.ceil(Math.max(0,...finite)));
 const ticks=placement?Array.from(new Set([1,Math.ceil((max+1)/2),max])):[max,min+(max-min)*.75,min+(max-min)*.5,min+(max-min)*.25,min];
 const graphHeight=148,top=10,left=42,right=20;
 const chartWidth=Math.max(width, left+right+Math.max(1,rows.length-1)*42);
 const x=(i:number)=>rows.length===1?(left+(chartWidth-right-left)/2):left+(chartWidth-right-left)*i/(rows.length-1);
 const y=(v:number)=>top+(placement?(v-min)/(max-min):1-(v-min)/(max-min))*graphHeight;
 const changeMetric=(i:number)=>{setMetric(i);setSelected(null)};
 useEffect(()=>{if(limit===0)scroll.current?.scrollToEnd({animated:false})},[limit,history.length]);
 if(!rows.length)return null;
 return <Card style={st.chartCard}>
  <Text style={st.overline}>📈 ROZWÓJ GRACZA</Text>
  <HScroll>{metrics.map((k,i)=><Chip key={k.key} label={k.name} active={metric===i} onPress={()=>changeMetric(i)}/>)}</HScroll>
  <View style={st.split}><View><Text style={st.big}>{valueLabel(chosenValue,m.digits,m.suffix)}</Text><Muted>{chosen?`FIFA Night #${chosen.official_no} • ${chosen.team}`:'—'}</Muted></View><View style={{alignItems:'flex-end',gap:3}}><Text style={st.small}>NAJLEPSZY W ZAKRESIE</Text><Text style={st.best}>{valueLabel(finite.length?(placement?Math.min(...finite):Math.max(...finite)):null,m.digits,m.suffix)}</Text></View></View>
  <View onLayout={e=>setWidth(Math.max(180,e.nativeEvent.layout.width))}>
   {finite.length?<ScrollView ref={scroll} horizontal showsHorizontalScrollIndicator={chartWidth>width} onContentSizeChange={()=>{if(chartWidth>width)scroll.current?.scrollToEnd({animated:false})}}>
    <View style={{width:chartWidth,height:graphHeight+top+32,backgroundColor:'#091725',borderRadius:12}}>
     {ticks.map((v,i)=><React.Fragment key={i}><View pointerEvents="none" style={{position:'absolute',left:left-5,right:8,top:y(v),height:1,backgroundColor:'#24384b'}}/><Text style={[st.axis,{top:y(v)-7,left:3}]}>{Number.isInteger(v)?v:v.toFixed(1)}{m.key==='win_pct'?'%':''}</Text></React.Fragment>)}
     {chosenIndex>=0?<View pointerEvents="none" style={{position:'absolute',left:x(chosenIndex)-12,top,width:24,height:graphHeight,backgroundColor:'#153b38',opacity:.65,borderRadius:10}}/>:null}
     {values.map((v,i)=>{const prev=values[i-1];if(i===0||v===null||prev==null)return null;const dx=x(i)-x(i-1),dy=y(v)-y(prev);const length=Math.hypot(dx,dy);return <View key={`line-${i}`} pointerEvents="none" style={{position:'absolute',width:length,height:3,left:(x(i)+x(i-1)-length)/2,top:(y(v)+y(prev))/2-1.5,backgroundColor:colors.green,borderRadius:2,transform:[{rotate:`${Math.atan2(dy,dx)}rad`}]}}/>})}
     {rows.map((row,i)=>{const v=values[i]??null;return <Pressable key={row.tournament_id} accessibilityRole="button" accessibilityLabel={`FIFA Night ${row.official_no}, ${valueLabel(v,m.digits,m.suffix)}`} onPress={()=>setSelected(row.tournament_id)} style={{position:'absolute',top:0,left:x(i)-19,width:38,height:graphHeight+top+32}}>{v!==null?<View style={{position:'absolute',left:i===chosenIndex?12:15,top:y(v)-(i===chosenIndex?7:4),width:i===chosenIndex?14:8,height:i===chosenIndex?14:8,borderRadius:8,backgroundColor:i===chosenIndex?colors.green:'#091725',borderWidth:2,borderColor:colors.green}}/>:null}<Text style={[st.axis,{position:'absolute',left:0,right:0,textAlign:'center',top:graphHeight+top+9,color:i===chosenIndex?colors.green:colors.muted,fontWeight:i===chosenIndex?'900':'500'}]}>#{row.official_no}</Text></Pressable>})}
    </View>
   </ScrollView>:<View style={st.empty}><Muted center>Brak zapisanych danych dla tej statystyki w wybranym zakresie.</Muted></View>}
  </View>
  <View style={st.split}><Text style={st.small}>ZAKRES</Text><View style={{flexDirection:'row',gap:5}}>{[5,10,0].map(n=><Chip key={n} label={n?String(n):'Wszystkie'} active={limit===n} onPress={()=>{setLimit(n);setSelected(null)}}/>)}</View></View>
  <Muted>{placement?'1. miejsce na górze. Niedokończone turnieje nie mają miejsca.':m.key==='xg_per_match'?'Tylko wiarygodne Summary. Brak danych = przerwa na wykresie.':m.key==='elo'?'ELO po ostatnim meczu gracza w danym FIFA Night (także wcześniejsze 1v1).':m.key==='win_pct'?'Wygrane obejmują rozstrzygnięcia po karnych.':'Gole z gry, bez technicznego +1 w finale DE.'}</Muted>
 </Card>;
}

export function TournamentCareer({visible,onClose,history,onOpen}:{visible:boolean;onClose:()=>void;history:CareerRow[];onOpen:(id:string)=>void}){
 const [limit,setLimit]=useState(10);
 useEffect(()=>{if(visible)setLimit(10)},[visible]);
 return <Modal visible={visible} animationType="slide" onRequestClose={onClose}><View style={st.modal}><View style={st.head}><View style={{flex:1}}><Text style={st.title}>Historia turniejowa</Text><Muted>{history.length} oficjalnych FIFA Night</Muted></View><Pressable accessibilityLabel="Zamknij" onPress={onClose}><Text style={st.close}>×</Text></Pressable></View><ScrollView contentContainerStyle={st.body}>
 {history.slice(0,limit).map(r=><Pressable key={r.tournament_id} onPress={()=>onOpen(r.tournament_id)}><Card><View style={st.split}><Text style={{fontSize:29}}>{r.place===1?'🥇':r.place===2?'🥈':r.place===3?'🥉':'🏆'}</Text><View style={{flex:1}}><Text style={st.name}>FIFA Night #{r.official_no}</Text><Muted>{dateLabel(r.date)} • {r.game_version||''} • {r.team}</Muted></View><Pill text={r.status==='abandoned'?'NIEDOKOŃCZONY':r.place!=null?`${r.place}. MIEJSCE`:'BRAK MIEJSCA'} tone={r.place===1?'green':r.status==='abandoned'?'amber':'muted'}/><Text style={{color:colors.muted,fontSize:20}}>›</Text></View><View style={{flexDirection:'row',gap:12,flexWrap:'wrap'}}><Text style={{color:colors.green,fontWeight:'800'}}>{r.w}W</Text><Text style={{color:colors.muted,fontWeight:'800'}}>{r.d}R</Text><Text style={{color:colors.red,fontWeight:'800'}}>{r.l}P</Text><Text style={{color:colors.text}}>{r.gf}:{r.ga} • {r.matches} M</Text></View></Card></Pressable>)}
 {!history.length?<Muted>Brak zakończonych lub niedokończonych oficjalnych turniejów.</Muted>:null}
 {limit<history.length?<Chip label="Pokaż kolejne 10" onPress={()=>setLimit(limit+10)}/>:null}
 </ScrollView></View></Modal>;
}
const st=StyleSheet.create({chartCard:{gap:10},overline:{color:colors.green,fontSize:12,fontWeight:'900',letterSpacing:1},split:{flexDirection:'row',alignItems:'center',justifyContent:'space-between',gap:8},big:{color:colors.text,fontSize:32,fontWeight:'900'},best:{color:colors.green,fontSize:19,fontWeight:'900'},small:{color:colors.muted,fontSize:10,fontWeight:'800'},axis:{position:'absolute',color:colors.muted,fontSize:10},empty:{height:115,backgroundColor:'#091725',borderRadius:12,justifyContent:'center',padding:18},modal:{flex:1,backgroundColor:colors.bg,paddingTop:38},head:{flexDirection:'row',alignItems:'center',paddingHorizontal:15,paddingBottom:10,gap:8},title:{color:colors.text,fontSize:24,fontWeight:'900'},close:{color:colors.text,fontSize:30,paddingHorizontal:5},body:{padding:15,paddingBottom:48,gap:9},name:{color:colors.text,fontSize:15,fontWeight:'900'}});
