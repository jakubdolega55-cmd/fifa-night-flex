import React, {useState} from 'react';
import {StyleSheet, Text, View} from 'react-native';
import {Btn, Card, Input, Muted, Pill, SectionTitle} from './ui';
import {colors} from './theme';

type Band={label:string;outcome:string;sign:number;margin:number;end:number|null;low:number;high:number|null};
type OddsRow={player_id:string;name:string;champ:number;final:number;delta?:number};
export type NightAnalysis={
  scenarios?:{title:string;bands:Band[];note:string}|null;
  forecast?:{pending?:boolean;unavailable?:boolean;rows?:OddsRow[];final_label?:string}|null;
};

const pct=(n:number)=>n>0&&n<0.1?'<0,1%':n>99.9&&n<100?'>99,9%':n.toFixed(1).replace('.',',')+'%';
const delta=(n?:number)=>n==null?'—':(n>0?'+':'')+n.toFixed(2).replace('.',',');

function Scenarios({data,home,away}:{data:NonNullable<NightAnalysis['scenarios']>;home:string;away:string}){
  const [scores,update]=useState(['','']);
  const x=Number(scores[0]),y=Number(scores[1]);
  const gap=Math.abs(x-y), low=Math.min(x,y);
  const active=scores.every(v=>v!=='');
  const bands=active?data.bands.filter(r=>r.sign===Math.sign(x-y)&&gap>=r.margin&&(r.end==null||gap<=r.end)
    &&low>=r.low&&(r.high==null||low<=r.high)):data.bands;
  return <Card>
    <Pill text="SCENARIUSZE" tone="blue"/>
    <SectionTitle>{data.title}</SectionTitle>
    <Muted>Wpisz próbny wynik lub sprawdź wszystkie warianty poniżej. Ten podgląd niczego nie zapisuje.</Muted>
    <View style={s.row}>{[home,away].map((name,i)=><View key={i} style={{flex:1,gap:5}}>
      <Text style={s.strong}>{name}</Text>
      <Input accessibilityLabel={'Próbny wynik • '+name} style={{textAlign:'center'}} placeholder="–" keyboardType="number-pad"
        value={scores[i]} maxLength={3} onChangeText={(text:string)=>update(prev=>prev.map((v,j)=>i===j?text.replace(/[^0-9]/g,''):v))}/>
    </View>)}</View>
    {active?<Btn tone="ghost" small title="Pokaż wszystkie warianty" onPress={()=>update(['',''])}/>:null}
    {bands.map(r=><View key={[r.sign,r.margin,r.low].join('/')} style={s.variant}>
      <Text style={[s.strong,{color:colors.cyan}]}>{active?x+' : '+y:r.label}</Text>
      <Text style={s.body}>{r.outcome}</Text>
    </View>)}
    <Muted>{data.note}</Muted>
  </Card>;
}

export function NightLive({analysis,facts,home,away,fixture}:{analysis?:NightAnalysis|null;facts?:string[];home:string;away:string;fixture:string}){
  const [open,setOpen]=useState(false);
  const f=analysis?.forecast;
  return <>
    {facts?.length?<Card><Pill text="PRZED PIERWSZYM GWIZDKIEM" tone="green"/>
      {facts.map((line,i)=><Text key={i} style={s.body}>{line}</Text>)}</Card>:null}
    {analysis?.scenarios?<Scenarios key={fixture} data={analysis.scenarios} home={home} away={away}/>:null}
    {f?<Card>
      <SectionTitle>Szanse na tytuł</SectionTitle>
      {f.pending?<Muted>Trwa 10 000 symulacji. Prognoza pojawi się po odświeżeniu danych.</Muted>
      :f.unavailable?<Muted>Prognoza chwilowo niedostępna.</Muted>
      :f.rows?.length?<><View style={s.row}>
        <Text style={[s.name,s.head]}>Gracz</Text><Text style={[s.value,s.head]}>{f.final_label}</Text>
        <Text style={[s.value,s.head]}>Tytuł</Text><Text style={[s.value,s.head]}>Δ (pp)</Text>
      </View>
      {f.rows.slice(0,open?undefined:3).map(r=><View key={r.player_id} style={{gap:6}}>
        <View style={s.row}><Text style={[s.strong,s.name]}>{r.name}</Text>
          <Text style={s.value}>{pct(r.final)}</Text>
          <Text style={[s.value,{color:colors.green}]}>{pct(r.champ)}</Text>
          <Text style={[s.value,{color:r.delta?(r.delta>0?colors.green:colors.red):colors.muted}]}>{delta(r.delta)}</Text>
        </View><View style={s.track}><View style={{backgroundColor:colors.green,height:3,width:r.champ+'%' as `${number}%`}}/></View>
      </View>)}
      {f.rows.length>3?<Btn small tone="secondary" title={open?'Zwiń do TOP 3':'Pokaż wszystkich ('+f.rows.length+')'} onPress={()=>setOpen(!open)}/>:null}
      <Muted>10 000 symulacji • ELO, siła drużyn i drabinka. Δ to zmiana szans na tytuł od poprzedniego wyniku. 0% i 100% opisują symulacje, nie przesądzają o awansie.</Muted>
      </>:null}
    </Card>:null}
  </>;
}

const s=StyleSheet.create({
  row:{flexDirection:'row',alignItems:'center',gap:6},
  variant:{gap:3,borderTopWidth:1,borderTopColor:colors.border,paddingTop:9},
  strong:{fontSize:13,fontWeight:'800',color:colors.text},
  body:{fontSize:14,lineHeight:20,color:colors.text},
  name:{flex:1,minWidth:0},
  value:{width:'21%',textAlign:'right',fontVariant:['tabular-nums'],fontWeight:'700',fontSize:12,color:colors.text},
  head:{fontSize:11,color:colors.muted},
  track:{backgroundColor:colors.border,height:3,borderRadius:2,overflow:'hidden'},
});
