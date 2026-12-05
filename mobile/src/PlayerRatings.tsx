import React,{useState} from 'react';
import {View,Text} from 'react-native';
import {Card,Metric} from './ui';
import {colors} from './theme';
type Axis={key:string;label:string;value:number|null;matches:number};
// Native Views only, same drawing technique as PlayerDevelopment: works on APK and web.
function Line({a,b,color,width=1}:{a:{x:number;y:number};b:{x:number;y:number};color:string;width?:number}){
 const dx=b.x-a.x,dy=b.y-a.y,len=Math.hypot(dx,dy);
 return <View pointerEvents="none" style={{position:'absolute',height:width,width:len,left:(a.x+b.x-len)/2,top:(a.y+b.y-width)/2,backgroundColor:color,transform:[{rotate:`${Math.atan2(dy,dx)}rad`}]}}/>;
}
export function PlayerRatings({elo,dna}:{elo?:any;dna?:{axes:Axis[];style:string|null;style_reason?:string;min_matches:number;finishing_detail?:{goals:number;shots:number;xg:number;conversion_pct:number;goals_per_xg:number|null;reference_conversion_pct:number;reference_goals_per_xg:number;reference_matches:number;reference_source:string};results_detail?:{matches:number;wins:number;draws:number;losses:number}}}){
 const [width,setWidth]=useState(280);
 const scale=Math.min(1,width/320);
 const point=(i:number,r:number)=>({x:width/2+r*scale*Math.sin(i*Math.PI/3),y:125-r*scale*Math.cos(i*Math.PI/3)});
 const axes=dna?.axes||[];
 return <>
 {elo?<Card><Text style={{color:colors.green,fontSize:15,fontWeight:'900'}}>⚡ ELO</Text><View style={{flexDirection:'row',flexWrap:'wrap',gap:8}}><Metric value={Math.round(elo.elo)} label="Aktualne ELO"/><Metric value={`#${elo.rank}`} label="Pozycja"/><Metric value={Math.round(elo.peak)} label="Najwyższe ELO"/></View><Text style={{color:elo.last_delta>=0?colors.green:colors.red,fontWeight:'800'}}>{elo.last_delta>=0?'+':''}{elo.last_delta.toFixed(1)} po ostatnim meczu</Text></Card>:null}
 {axes.length===6?<Card><Text style={{color:colors.green,fontSize:12,fontWeight:'900',letterSpacing:1}}>🧬 PLAYER DNA</Text><Text style={{color:colors.text,fontSize:21,fontWeight:'900'}}>{dna?.style||'Profil w budowie'}</Text>
 <View onLayout={e=>setWidth(Math.max(1,e.nativeEvent.layout.width))} style={{width:'100%',height:250,alignItems:'center'}}><View style={{width,height:250}}>
 {[25,50,75,100].map(r=>axes.map((a,i)=><Line key={`${r}-${i}`} a={point(i,r*.78)} b={point((i+1)%6,r*.78)} color="#30455e"/>))}
 {axes.map((a,i)=><Line key={`axis-${i}`} a={point(i,0)} b={point(i,78)} color="#30455e"/>)}
 {axes.map((a,i)=>{const next=axes[(i+1)%6];return a.value!=null&&next?.value!=null?<Line key={`data-${i}`} a={point(i,a.value*.78)} b={point((i+1)%6,next.value*.78)} color={colors.green} width={2.5}/>:null})}
 {axes.map((a,i)=>{const p=point(i,a.value==null?0:a.value*.78),label=point(i,i===0||i===3?105:117);return <React.Fragment key={a.key}>{a.value!=null?<View style={{position:'absolute',left:p.x-3.5,top:p.y-3.5,width:7,height:7,borderRadius:4,backgroundColor:colors.green}}/>:null}<View style={{position:'absolute',left:label.x-52*scale,top:label.y-13,width:104*scale,alignItems:'center'}}><Text style={{color:colors.muted,fontSize:10,textAlign:'center'}}>{a.label}</Text><Text style={{color:a.value==null?colors.muted:colors.green,fontWeight:'900',fontSize:13}}>{a.value??'—'}</Text></View></React.Fragment>})}
 </View></View></Card>:null}
 </>;
}
