import {readFileSync} from 'node:fs';
import {createRequire} from 'node:module';
import assert from 'node:assert/strict';
const require=createRequire(import.meta.url),ts=require('typescript');
const source=readFileSync(new URL('../src/readCache.ts',import.meta.url),'utf8');
const js=ts.transpileModule(source,{compilerOptions:{module:ts.ModuleKind.ESNext,target:ts.ScriptTarget.ES2020}}).outputText;
const {cachedRead,clearReadCache,beginWrite,endWrite}=await import('data:text/javascript;base64,'+Buffer.from(js).toString('base64'));
let now=1000,calls=0;
const originalNow=Date.now;Date.now=()=>now;
try {
 const load=async()=>++calls;
 const [a,b]=await Promise.all([cachedRead('stats',load),cachedRead('stats',load)]);
 assert.equal(a,1);assert.equal(b,1);assert.equal(calls,1);
 now+=9999;assert.equal(await cachedRead('stats',load),1);
 now+=1;assert.equal(await cachedRead('stats',load),2);
 beginWrite();assert.equal(await cachedRead('stats',load),3);assert.equal(await cachedRead('stats',load),4);endWrite();
 assert.equal(await cachedRead('stats',load),5);
 let release;const old=cachedRead('old',()=>new Promise(r=>{release=r;}));await Promise.resolve();
 clearReadCache();const fresh=await cachedRead('old',async()=>42);release(7);await old;
 assert.equal(fresh,42);assert.equal(await cachedRead('old',async()=>99),42);
 await assert.rejects(cachedRead('error',async()=>{throw new Error('test')}));
 assert.equal(await cachedRead('error',async()=>8),8);
 console.log('PASS R42 read cache: shared requests, expiry, mutation and manual invalidation, old-response fence, retry after failure.');
} finally {Date.now=originalNow;clearReadCache();}
