// Run with the captured matcher and turn-memory source, isolating only external services.
// Silent launch turns must remain selectable by repeat instead of reviving an older volume command.
import assert from 'node:assert/strict';
import { test } from 'node:test';
import fs from 'node:fs';
import vm from 'node:vm';
import { spawnSync } from 'node:child_process';
import { createHash } from 'node:crypto';
import ts from 'typescript';
const transpile=code=>ts.transpileModule(code,{compilerOptions:{target:ts.ScriptTarget.ES2022,module:ts.ModuleKind.ESNext}}).outputText;
import { AsyncLocalStorage } from 'node:async_hooks';

const matcher=process.env.AISIS_ACTIVE_MATCHER_SOURCE;
assert.ok(matcher,'AISIS_ACTIVE_MATCHER_SOURCE must be the captured actual production matcher or its patched result');
const file=fs.readFileSync(matcher,'utf8');
const memory=process.env.AISIS_TURN_MEMORY_SOURCE;
assert.ok(memory,'AISIS_TURN_MEMORY_SOURCE must be the captured actual production turn-memory.ts');
const memoryFile=fs.readFileSync(memory,'utf8');
assert.equal(createHash('sha256').update(memoryFile).digest('hex'),'0c2ee7e4be189e6d5c159f23a5492459c2d4b850102b1b4690bfb64c84ef3c19','regressions require the pinned actual turn-memory source');
function importedNames(specifier){
const names=new Set();
for(const match of file.matchAll(/import\s+([\s\S]*?)\s+from\s+['"]([^'"]+)['"]/g)){
 if(match[2]!==specifier)continue;
 if(match[1].trim().startsWith('{')){
  for(const name of match[1].slice(1,-1).split(',')){const item=name.trim().replace(/^type\s+/,'');if(item)names.add(item)}
 }else names.add('default');
}
 return names;
}
async function load(current='on',appId='com.netflix.ninja',responseStatus=200,stale=false,native={}){
 const epoch=Date.now();let clockOffset=0,nextTimer=1,pump;
 const pendingTimers=new Map();let firedTimers=0;
 class Clock extends Date {
  constructor(...args){super(...(args.length?args:[epoch+clockOffset]))}
  static now(){return epoch+clockOffset}
 }
 // A host event-loop turn lets immediate readiness settle before advancing virtual deadlines.
 // Keep this scheduler per VM: global mock timers would also fake the real transport-abort checks.
 function schedulePump(){
  if(pump!==undefined||pendingTimers.size===0)return;
  pump=setImmediate(()=>{
   pump=undefined;
   const next=[...pendingTimers].sort((a,b)=>a[1].at-b[1].at||a[0]-b[0])[0];
   if(next===undefined)return;
   const [id,timer]=next;
   pendingTimers.delete(id);clockOffset=Math.max(clockOffset,timer.at);firedTimers++;
   timer.fn();schedulePump();
  });
 }
 function scheduleTimeout(fn,ms){
  const id=nextTimer++;
  pendingTimers.set(id,{fn,at:clockOffset+ms});schedulePump();return id;
 }
 function cancelTimeout(id){
  pendingTimers.delete(id);
  if(pendingTimers.size===0&&pump!==undefined){clearImmediate(pump);pump=undefined}
 }
 const abortObservation={abortEvents:0,watchdogFired:0,pendingWatchdogs:0};
 const calls=[],reads=[],state={state:current,attributes:native.attributes??{app_id:appId}};
 const postResponse=async(pathname,options)=>{
   calls.push({path:pathname,body:JSON.parse(options.body)});await native.gate;
   if(native.postMode==='response-lost')throw new TypeError('synthetic accepted response loss');
   if(native.postMode==='timeout'){
    let hold,onAbort;
    try {await new Promise((resolve,reject)=>{
     abortObservation.pendingWatchdogs++;
     hold=setTimeout(()=>{abortObservation.watchdogFired++;reject(new Error('production abort signal did not fire'))},3500);
     onAbort=()=>{abortObservation.abortEvents++;reject(options.signal.reason)};
     options.signal.addEventListener('abort',onAbort,{once:true});
    })}finally{
     clearTimeout(hold);abortObservation.pendingWatchdogs--;
     options.signal.removeEventListener('abort',onAbort);
    }
   }
   return new Response(native.responseBody??'[]',{status:native.responseStatus??responseStatus,headers:native.responseHeaders??{}});
 };
 const fetch=async(url,options={})=>{
  const pathname=new URL(url).pathname;
  if(pathname==='/api/template')return new Response('');
  if(options.method==='POST')return await postResponse(pathname,options);
  if(pathname==='/api/states/'+(native.entity??'media_player.televizor')){reads.push(native.entity??'media_player.televizor');await native.readGate;if(native.readMode==='never')return await new Promise(()=>{});return new Response(JSON.stringify(state),{headers:stale?{'x-aisis-cache':'stale'}:{}})}
  if(pathname==='/api/states/sensor.living_room_fireplace'){
   reads.push('sensor.living_room_fireplace');
   const proof={state:'playing',attributes:{owned:true,file_matches:true,repeat:native.repeat??'one',observed_at:new Clock().toISOString(),...native.proof}};
   return new Response(JSON.stringify(proof),{headers:native.proofStale?{'x-aisis-cache':'stale'}:{}});
  }
  if(pathname==='/api/states')return new Response('[]');
  return new Response('');
 };
 const context=vm.createContext({console,fetch,Response,AbortSignal:native.nonAbortingSignal?{timeout:()=>new AbortController().signal}:AbortSignal,URL,Map,Set,Date:Clock,JSON,Number,String,Promise,
  setTimeout:scheduleTimeout,clearTimeout:cancelTimeout,
  process:{env:{AISIS_HA_URL:'http://ha.test',AISIS_HA_TOKEN:'test-only-token',AISIS_FAST_EARCON:native.earcon??'off'}}});
 const generic={
  allowCorrection:()=>false,confirmationQuestion:()=>'',describeCorrection:()=>'',eligible:()=>false,endsMidPhrase:()=>false,noteAsked:()=>{},requestCorrection:async()=>null,shadowOnly:()=>true,
  parseEndDialog:()=>null,matchEntityQuery:()=>({confidence:0,kind:'none',text:''}),
  composeNumeral:()=>({value:0}),editDistance:()=>99,NUMBER_WORDS:{},normalize:s=>s.toLowerCase().replace(/ё/g,'е').trim(),parseNumbers:()=>[],splitSentences:s=>[s],tokenize:s=>s.split(/\s+/),
  decideCatalog:()=>({tier:'llm'}),isNarrativeVerbForm:()=>false,LIGHT_WORDS:[],OFF_VERBS:['выключ'],ON_VERBS:['включ'],parseUtterance:()=>({tokens:[]}),
  tryMediaControl:async()=>null,tryMusicIntent:async()=>null,parseMediaControl:()=>null,shadowClassify:()=>{},
  DEFAULT_VOLUME_STEP_PCT:10,doneText:()=>'',failureText:()=>'',findSetting:()=>null,getSettings:()=>[],getValue:()=>null,matchSettingQuery:()=>null,postValue:()=>null,queryAnswer:()=>'',refreshSettings:async()=>{},volumeLevels:()=>1,volumeStepPct:()=>10,
  getLogger:()=>({info:()=>{},debug:()=>{},warn:()=>{},error:()=>{}}),encodeProtobufStruct:x=>x,default:{},
  AsyncLocalStorage,readFileSync:()=>{throw Error('no config file')},writeFileSync:()=>{}
 };
 const cache=new Map();
 async function linker(specifier){
  if(cache.has(specifier))return cache.get(specifier);
  let mod;
  if(specifier==='./turn-memory'){
   mod=new vm.SourceTextModule(transpile(memoryFile),{context,identifier:'actual-turn-memory'});
  }else if(specifier==='./tv-app-intents'){
   const code=fs.readFileSync(new URL('../src/backend/tv-app-intents.ts',import.meta.url),'utf8');
   mod=new vm.SourceTextModule(transpile(code),{context,identifier:'tv-app-intents'});
  }else{
   const names=importedNames(specifier);
   mod=new vm.SyntheticModule([...names],function(){for(const name of names)this.setExport(name,generic[name])},{context});
  }
  cache.set(specifier,mod);await mod.link(linker);return mod;
 }
 const entry=new vm.SourceTextModule(transpile(file),{context,identifier:'actual-ha-intents'});
 await entry.link(linker);await entry.evaluate();
 return {calls,reads,state,abortState:()=>({...abortObservation}),transport:native,match:entry.namespace.matchFastIntent,memory:cache.get('./turn-memory').namespace,advance:ms=>{clockOffset+=ms},timerState:()=>({pending:pendingTimers.size,fired:firedTimers,elapsed:clockOffset}),idle:async()=>await new Promise(setImmediate)};
}
test('actual matcher routes app before generic device/music recognition, using nonblocking script service',async()=>{
 for(const [phrase,entity,packageId] of [
  ['открой Netflix','script.living_room_netflix','com.netflix.ninja'],
  ['включи Ютуб на телевизоре','script.living_room_youtube','com.google.android.youtube.tv'],
  ['запусти Ютьюб','script.living_room_youtube','com.google.android.youtube.tv']
 ]){
  const api=await load('on',packageId);
  const result=await api.match(phrase,{origin:'voice'});
  assert.deepEqual(api.calls,[{path:'/api/services/script/turn_on',body:{entity_id:entity}}],phrase);
  assert.equal(result.kind,'reply');assert.equal(result.text,null);
 }
});
test('actual matcher preserves service error and stale/off state boundaries',async()=>{
 for(const [status,state,stale] of [[500,'on',false],[202,'on',false],[200,'off',false],[200,'on',true]]){
  const api=await load(state,'com.netflix.ninja',status,stale);
  const result=await api.match('включи Netflix на телевизоре');
  assert.equal(api.calls.length,1);
  assert.equal(api.calls[0].path,'/api/services/script/turn_on');
  assert.equal(result.kind,'reply');assert.equal(typeof result.text,'string');assert.ok(result.text.length);
 }
});

test('actual matcher targets Kodi for fireplace and never dispatches a TV app script',async()=>{
 const marker='fireplace-fastily-1080p.webm';
 for(const phrase of ['открой камин на проекторе','включи камин','запусти на проекторе камин']){
  const api=await load('playing',undefined,200,false,{entity:'media_player.home',attributes:{media_title:marker}});
  const result=await api.match(phrase,{origin:'voice'});
  assert.deepEqual(api.calls,[{path:'/api/services/script/turn_on',body:{entity_id:'script.living_room_fireplace'}}]);
  assert.ok(api.reads.includes('media_player.home'));assert.ok(api.reads.includes('sensor.living_room_fireplace'));assert.ok(api.reads.every(id=>['media_player.home','sensor.living_room_fireplace'].includes(id)));
  assert.equal(result.kind,'reply');assert.equal(result.text,null);
 }
});
test('actual fireplace matcher preserves service failure, stale and wrong-video boundaries',async()=>{
 for(const [status,state,stale,title,repeat='one'] of [[500,'playing',false,'fireplace-fastily-1080p.webm'],[202,'playing',false,'fireplace-fastily-1080p.webm'],[200,'idle',false,'fireplace-fastily-1080p.webm'],[200,'playing',true,'fireplace-fastily-1080p.webm'],[200,'playing',false,'another.webm'],[200,'playing',false,'fireplace-fastily-1080p.webm','off'],[200,'playing',false,'fireplace-fastily-1080p.webm','all']]){
  const api=await load(state,undefined,status,stale,{entity:'media_player.home',attributes:{media_title:title},repeat});
  const result=await api.match('открой камин на проекторе');
  assert.equal(api.calls.length,1);assert.equal(api.calls[0].path,'/api/services/script/turn_on');
  assert.equal(api.calls[0].body.entity_id,'script.living_room_fireplace');
  assert.equal(result.kind,'reply');assert.equal(typeof result.text,'string');assert.ok(result.text.length);
 }
});

test('actual fireplace matcher rejects stale or foreign readiness even with the right playing title',async()=>{
 for(const native of [
  {proof:{owned:false}},{proof:{file_matches:false}},
  {proof:{observed_at:'2000-01-01T00:00:00Z'}},{proofStale:true}
 ]){
  const api=await load('playing',undefined,200,false,{entity:'media_player.home',attributes:{media_title:'fireplace-fastily-1080p.webm'},...native});
  const result=await api.match('включи камин на проекторе');
  assert.equal(api.calls.length,1);assert.equal(result.kind,'reply');assert.equal(typeof result.text,'string');assert.ok(result.text.length);
 }
});

const launches=[
 {phrase:'открой Netflix',entity:'script.living_room_netflix',state:'on',native:{}},
 {phrase:'включи камин на проекторе',entity:'script.living_room_fireplace',state:'playing',native:{entity:'media_player.home',attributes:{media_title:'fireplace-fastily-1080p.webm'}}}
];
function noVolume(result){
 assert.ok(!result?.quasarDirectives?.some(d=>/^sound_/.test(d.Name)),'repeat must not replay the older volume command');
}
async function priorVolume(api,origin='voice'){
 const volume=await api.match('громче',{origin,speakerLevel:4});
 assert.equal(volume.text,null);
 assert.ok(volume.quasarDirectives.some(d=>/^sound_/.test(d.Name)),'seed the real matcher volume action');
 assert.equal(api.memory.latestTurn('command').action.resolved.type,'volume');
}
for(const launch of launches){
 test(`actual memory: confirmed ${launch.entity} replaces old volume for explicit repeats`,async()=>{
  for(const repeat of ['повтори','повтори последнюю команду']){
   const api=await load(launch.state,undefined,200,false,{...launch.native,earcon:'on'});
   await priorVolume(api);
   const launched=await api.match(launch.phrase,{origin:'voice'});
   assert.equal(launched.text,null);
   assert.deepEqual(Array.from(launched.quasarDirectives,d=>d.Name),['local_audio_file_play']);
   const repeated=await api.match(repeat,{origin:'voice'});
   noVolume(repeated);
   assert.equal(repeated.text,null);
   assert.deepEqual(Array.from(repeated.quasarDirectives,d=>d.Name),['local_audio_file_play']);
   assert.deepEqual(api.calls.map(c=>c.body.entity_id),[launch.entity,launch.entity]);
   assert.equal(api.memory.latestTurn('command').heard,launch.phrase);
  }
 });
 test(`actual memory: pending and failed ${launch.entity} repeat the truthful reply without dispatch`,async()=>{
  for(const [status,state,stale] of [[200,'off',false],[200,launch.state,true],[500,launch.state,false],[202,launch.state,false]]){
   const api=await load(state,undefined,status,stale,launch.native);
   await priorVolume(api);
   const launched=await api.match(launch.phrase,{origin:'voice'});
   assert.equal(typeof launched.text,'string');assert.ok(launched.text.length);
   const repeated=await api.match('повтори',{origin:'voice'});
   noVolume(repeated);assert.equal(repeated.text,launched.text);
   assert.equal(api.calls.length,1);
   assert.equal(api.memory.latestTurn('any').heard,launch.phrase);
  }
 });
 test(`actual memory: explicit repeat of ${launch.entity} uses the same pending verification path`,async()=>{
  const api=await load(launch.state,undefined,200,false,launch.native);
  await priorVolume(api);await api.match(launch.phrase,{origin:'voice'});
  api.state.state='off';
  const repeated=await api.match('повтори',{origin:'voice'});
  noVolume(repeated);
  assert.equal(typeof repeated.text,'string');assert.match(repeated.text,/пока не подтверждено/);
  assert.deepEqual(api.calls.map(c=>c.body.entity_id),[launch.entity,launch.entity]);
 });
 test(`actual memory: answer-only repeat after ${launch.entity} preserves the last spoken answer`,async()=>{
  const api=await load(launch.state,undefined,200,false,launch.native);
  const answer=await api.match('2 + 2',{origin:'voice'});
  assert.equal(answer.text,'Четыре');
  await api.match(launch.phrase,{origin:'voice'});
  assert.equal((await api.match('повтори ответ',{origin:'voice'})).text,answer.text);
  assert.equal(api.calls.length,1);
  assert.equal(api.memory.latestTurn('command').heard,launch.phrase);
 });
 test(`actual memory: confirmed ${launch.entity} expires with the existing repeat TTL`,async()=>{
  const api=await load(launch.state,undefined,200,false,launch.native);
  await priorVolume(api);await api.match(launch.phrase,{origin:'voice'});
  api.advance(api.memory.REPEAT_TTL_MS+1);
  assert.equal(api.memory.latestTurn('any'),null);
  noVolume(await api.match('повтори',{origin:'voice'}));
  assert.equal(api.calls.length,1);
 });
 test(`actual memory: overlapping text volume cannot replace voice ${launch.entity}`,async()=>{
  let release;
  const gate=new Promise(resolve=>{release=resolve});
  const api=await load(launch.state,undefined,200,false,{...launch.native,gate});
  await priorVolume(api);
  const launching=api.match(launch.phrase,{origin:'voice'});
  await api.match('громче',{origin:'text',speakerLevel:4});
  release();await launching;
  assert.equal(api.memory.latestTurn('any').heard,launch.phrase);
  noVolume(await api.match('повтори',{origin:'voice'}));
  assert.deepEqual(api.calls.map(c=>c.body.entity_id),[launch.entity,launch.entity]);
 });
}


for(const launch of launches){
 for(const mode of ['proxy-unknown','response-lost','timeout','unconfirmed202']){
  test(`client acknowledgement: ${launch.entity} ${mode} stays uncertain with a real-memory barrier`,async()=>{
   const status=mode==='proxy-unknown'?502:mode==='unconfirmed202'?202:200;
   const api=await load(launch.state,undefined,status,false,{
    ...launch.native,earcon:'on',postMode:mode,
    responseHeaders:mode==='proxy-unknown'?{'x-aisis-delivery':'unknown'}:{},
    responseBody:JSON.stringify({delivery:'unknown',queued:false})
   });
   await priorVolume(api);
   const start=Date.now();
   const result=await api.match(launch.phrase,{origin:'voice'});
   const elapsed=Date.now()-start;
   assert.equal(result.kind,'reply');
   assert.equal(result.text,'Доставка команды не подтверждена. Она могла выполниться.');
   assert.equal(result.quasarDirectives.length,0,'uncertainty must not emit success earcon');
   assert.equal(api.reads.length,0,'pre-existing successful state must not confirm unknown delivery');
   assert.equal(api.calls.length,1,'only one launch POST');
   assert.ok(elapsed<4200,'reply must retain the four-second deadline');
   if(mode==='timeout'){
    assert.ok(elapsed>=2800,'exercise the real three-second abort signal');
    assertTransportAbort(api,elapsed);
   }
   for(const repeat of ['повтори','повтори последнюю команду']){
    const repeated=await api.match(repeat,{origin:'voice'});
    noVolume(repeated);
    assert.equal(repeated.text,result.text,'repeat must preserve uncertainty rather than older commands');
    assert.equal(repeated.quasarDirectives.length,0);
   }
   assert.equal(api.calls.length,1,'uncertain launch must not be replayed by repeat');
  });
 }
 test(`client acknowledgement: ${launch.entity} pending launch blocks an older command-specific repeat`,async()=>{
  const api=await load('off',undefined,200,false,launch.native);
  await priorVolume(api);
  const result=await api.match(launch.phrase,{origin:'voice'});
  assert.match(result.text,/Команда отправлена.*пока не подтверждено/);
  const repeated=await api.match('повтори последнюю команду',{origin:'voice'});
  noVolume(repeated);assert.equal(repeated.text,result.text);assert.equal(api.calls.length,1);
 });
 test(`client acknowledgement: ${launch.entity} actual HTTP auth rejection remains a known rejection`,async()=>{
  for(const status of [401,403]){
   const api=await load(launch.state,undefined,status,false,{...launch.native,earcon:'on'});
   const result=await api.match(launch.phrase,{origin:'voice'});
   assert.match(result.text,/Не удалось выполнить/);
   assert.doesNotMatch(result.text,/могла выполниться|Команда отправлена/);
   assert.equal(result.quasarDirectives.length,0);assert.equal(api.reads.length,0);assert.equal(api.calls.length,1);
  }
 });
}

for(const launch of launches){
 test(`repeated launch delivery: ${launch.entity} response loss replaces its older confirmed history`,async()=>{
  const api=await load(launch.state,undefined,200,false,{...launch.native,earcon:'on'});
  await priorVolume(api);
  assert.equal((await api.match(launch.phrase,{origin:'voice'})).text,null);
  api.transport.postMode='response-lost';
  const uncertain=await api.match('повтори',{origin:'voice'});
  assert.equal(uncertain.text,'Доставка команды не подтверждена. Она могла выполниться.');
  assert.equal(api.calls.length,2,'the explicit first repeat makes one launch request');
  for(const repeat of ['повтори','повтори последнюю команду']){
   const repeated=await api.match(repeat,{origin:'voice'});
   assert.equal(repeated.text,uncertain.text);noVolume(repeated);
  }
  assert.equal(api.calls.length,2,'uncertain repeat outcome must replace its prior confirmed action');
 });
}

// Keep the full matcher and real memory across each consecutive-repeat chain.
const nonconfirmedRepeats=[
 ['readiness-off',{state:'off'}],
 ['rejected401',{responseStatus:401}],
 ['rejected403',{responseStatus:403}],
 ['rejected500',{responseStatus:500}],
 ['proxy-unknown',{responseStatus:502,responseHeaders:{'x-aisis-delivery':'unknown'}}],
 ['response-lost',{postMode:'response-lost'}],
 ['unconfirmed202',{responseStatus:202}]
];
for(const launch of launches){
 for(const [outcome,transport] of nonconfirmedRepeats){
  test(`consecutive launch repeats: ${launch.entity} ${outcome} becomes a spoken barrier`,async()=>{
   for(const firstRepeat of ['повтори','повтори последнюю команду']){
    const api=await load(launch.state,undefined,200,false,{...launch.native,earcon:'on'});
    await priorVolume(api);
    assert.equal((await api.match(launch.phrase,{origin:'voice'})).text,null);
    Object.assign(api.transport,transport);
    if(transport.state!==undefined)api.state.state=transport.state;
    const failedRepeat=await api.match(firstRepeat,{origin:'voice'});
    assert.equal(typeof failedRepeat.text,'string');assert.ok(failedRepeat.text.length);
    assert.equal(failedRepeat.quasarDirectives.length,0);
    assert.equal(api.calls.length,2,'only the initial explicit repeat launches once');
    const barrier=api.memory.latestTurn('any');
    // Readiness and delivery recover: a leaked old action would now launch successfully.
    Object.assign(api.transport,{postMode:undefined,responseStatus:200,responseHeaders:{}});
    api.state.state=launch.state;
    for(const nextRepeat of ['повтори','повтори последнюю команду','повтори']){
     const repeated=await api.match(nextRepeat,{origin:'voice'});
     assert.equal(api.calls.length,2,`${outcome}: later ${nextRepeat} must not dispatch again`);
     assert.equal(repeated.text,failedRepeat.text);noVolume(repeated);
     assert.equal(repeated.quasarDirectives.length,0);
    }
    assert.equal(barrier.heard,launch.phrase,'record the launch provenance, not the repeat phrase');
    assert.equal(barrier.spoken,failedRepeat.text);
    assert.equal(barrier.action?.resolved.type,'say','spoken launch outcome must be eligible in command history');
    assert.equal(barrier.action.resolved.text,failedRepeat.text);
    assert.equal(api.memory.latestTurn('any'),barrier,'repeating a barrier must not refresh or fill history');
   }
  });
 }
 test(`nonconfirmed repeat lifetime: ${launch.entity} preserves expiry and bounded history`,async()=>{
  const api=await load(launch.state,undefined,200,false,{...launch.native});
  await priorVolume(api);await api.match(launch.phrase,{origin:'voice'});
  api.state.state='off';
  const pending=await api.match('повтори',{origin:'voice'});
  assert.equal(typeof pending.text,'string');
  const barrier=api.memory.latestTurn('any');
  assert.equal(barrier.spoken,pending.text);
  api.advance(api.memory.REPEAT_TTL_MS+1);
  assert.equal(api.memory.latestTurn('any'),null);
  assert.equal(await api.match('повтори',{origin:'voice'}),null);
  assert.equal(api.calls.length,2);
  await priorVolume(api);
  for(let i=0;i<8;i++)await api.match('2 + 2',{origin:'voice'});
  assert.equal(api.memory.latestTurn('command'),null,'existing eight-turn ring must evict the old command');
 });
 test(`overlapping nonconfirmed repeat: ${launch.entity} retains voice launch provenance`,async()=>{
  const api=await load(launch.state,undefined,200,false,{...launch.native});
  await priorVolume(api);await api.match(launch.phrase,{origin:'voice'});
  let release;api.transport.gate=new Promise(resolve=>{release=resolve});
  api.transport.responseStatus=403;
  const repeating=api.match('повтори',{origin:'voice'});
  await api.match('громче',{origin:'text',speakerLevel:4});
  release();const rejected=await repeating;
  assert.equal(typeof rejected.text,'string');
  const barrier=api.memory.latestTurn('any');
  assert.equal(barrier.heard,launch.phrase);assert.equal(barrier.origin,'voice');
  assert.equal(barrier.spoken,rejected.text);
  api.transport.responseStatus=200;
  for(const phrase of ['повтори','повтори последнюю команду']){
   const repeated=await api.match(phrase,{origin:'voice'});
   assert.equal(api.calls.length,2);assert.equal(repeated.text,rejected.text);noVolume(repeated);
  }
 });
}
for(const origin of ['voice','text']){
 test(`ordinary ${origin} repeats keep the existing non-recording policy`,async()=>{
  const api=await load();
  const volume=await api.match('громче',{origin,speakerLevel:4});
  const command=api.memory.latestTurn('command');
  for(const phrase of ['повтори','повтори последнюю команду','повтори']){
   const repeated=await api.match(phrase,{origin,speakerLevel:4});
   assert.equal(repeated.text,volume.text);
   assert.ok(repeated.quasarDirectives.some(d=>/^sound_/.test(d.Name)));
   assert.equal(api.memory.latestTurn('any'),command);
  }
  const answer=await api.match('2 + 2',{origin});
  const spoken=api.memory.latestTurn('any');
  for(const phrase of ['повтори','повтори ответ','повтори']){
   assert.equal((await api.match(phrase,{origin})).text,answer.text);
   assert.equal(api.memory.latestTurn('any'),spoken);
  }
  assert.equal(api.calls.length,0);
 });
}

// Answer turns must not uncover a launch/volume action hidden by a newer launch outcome.
async function interveningAnswers(api,origin){
 for(const phrase of ['2 + 2','3 + 3','4 + 4'])assert.equal(typeof (await api.match(phrase,{origin})).text,'string');
 for(const phrase of ['повтори','повтори ответ']){
  const answer=await api.match(phrase,{origin});
  assert.equal(answer.text,'Восемь');noVolume(answer);
 }
}
function recoverDelivery(api,launch){
 Object.assign(api.transport,{postMode:undefined,responseStatus:200,responseHeaders:{}});
 api.state.state=launch.state;
}
for(const launch of launches){
 for(const phase of ['repeat','initial']){
  for(const [outcome,transport] of nonconfirmedRepeats){
   test(`command-history barrier: ${launch.entity} ${phase} ${outcome} survives intervening answers`,async()=>{
    for(const origin of ['voice','text']){
     const api=await load(launch.state,undefined,200,false,{...launch.native,earcon:'on'});
     await priorVolume(api,origin);
     if(phase==='repeat')assert.equal((await api.match(launch.phrase,{origin})).text,null);
     Object.assign(api.transport,transport);
     if(transport.state!==undefined)api.state.state=transport.state;
     const failed=await api.match(phase==='repeat'?'повтори':launch.phrase,{origin});
     assert.equal(typeof failed.text,'string');assert.ok(failed.text.length);
     const count=phase==='repeat'?2:1;assert.equal(api.calls.length,count);
     recoverDelivery(api,launch);
     await interveningAnswers(api,origin);
     assert.equal(api.calls.length,count,'answer/default-repeat turns do not dispatch');
     const repeated=await api.match('повтори последнюю команду',{origin});
     assert.equal(api.calls.length,count,'intervening answers must not revive a launch POST');
     noVolume(repeated);
     assert.equal(repeated.text,failed.text,'command repeat must select the launch outcome rather than old volume/launch');
     assert.equal(repeated.quasarDirectives.length,0);
     const barrier=api.memory.latestTurn('command');
     assert.equal(barrier.heard,launch.phrase);assert.equal(barrier.spoken,failed.text);
     await api.match('2 + 2',{origin});
     const again=await api.match('повтори последнюю команду',{origin});
     noVolume(again);assert.equal(again.text,failed.text);assert.equal(api.calls.length,count);
     assert.equal(api.memory.latestTurn('command'),barrier,'command repeat must not refresh the barrier');
    }
   });
  }
 }
 test(`command-history replacement: ${launch.entity} permits a newer eligible command`,async()=>{
  for(const origin of ['voice','text']){
   const api=await load(launch.state,undefined,200,false,{...launch.native});
   await priorVolume(api,origin);await api.match(launch.phrase,{origin});
   api.state.state='off';const pending=await api.match('повтори',{origin});assert.equal(typeof pending.text,'string');
   await interveningAnswers(api,origin);
   await priorVolume(api,origin);
   const volume=await api.match('повтори последнюю команду',{origin,speakerLevel:4});
   assert.ok(volume.quasarDirectives.some(d=>/^sound_/.test(d.Name)),'intentional newer volume command remains repeatable');
   assert.equal(api.calls.length,2);
   recoverDelivery(api,launch);
   assert.equal((await api.match(launch.phrase,{origin})).text,null);
   assert.equal((await api.match('повтори последнюю команду',{origin})).text,null);
   assert.equal(api.calls.length,4,'a newer confirmed launch and its explicit repeat each dispatch once');
  }
 });
 test(`command-history lifetime: ${launch.entity} obeys expiry and bounded eviction after answers`,async()=>{
  for(const mode of ['expiry','eviction']){
   const api=await load('off',undefined,200,false,{...launch.native});
   await priorVolume(api);await api.match(launch.phrase,{origin:'voice'});
   await interveningAnswers(api,'voice');
   if(mode==='expiry')api.advance(api.memory.REPEAT_TTL_MS+1);
   else for(let i=0;i<8;i++)await api.match('2 + 2',{origin:'voice'});
   assert.equal(api.memory.latestTurn('command'),null,'no eligible old action remains after the normal history bound');
   assert.equal(await api.match('повтори последнюю команду',{origin:'voice'}),null);
   assert.equal(api.calls.length,1);
  }
 });
 test(`command-history origin preference: ${launch.entity} keeps voice priority across text answers/commands`,async()=>{
  const api=await load('off',undefined,200,false,{...launch.native});
  await priorVolume(api);const pending=await api.match(launch.phrase,{origin:'voice'});
  await interveningAnswers(api,'voice');
  const injected=await api.match('громче',{origin:'text',speakerLevel:4});
  assert.ok(injected.quasarDirectives.some(d=>/^sound_/.test(d.Name)));
  await interveningAnswers(api,'text');
  const repeated=await api.match('повтори последнюю команду',{origin:'voice'});
  noVolume(repeated);assert.equal(repeated.text,pending.text);assert.equal(api.calls.length,1);
  await priorVolume(api,'voice');
  const newer=await api.match('повтори последнюю команду',{origin:'voice',speakerLevel:4});
  assert.ok(newer.quasarDirectives.some(d=>/^sound_/.test(d.Name)));
  assert.equal(api.calls.length,1);
 });
 test(`command-history overlap: ${launch.entity} records the outcome across concurrent and later answers`,async()=>{
  const api=await load(launch.state,undefined,200,false,{...launch.native});
  await priorVolume(api);await api.match(launch.phrase,{origin:'voice'});
  let release;api.transport.gate=new Promise(resolve=>{release=resolve});api.transport.responseStatus=403;
  const repeating=api.match('повтори',{origin:'voice'});
  await api.match('3 + 3',{origin:'text'});
  release();const rejected=await repeating;
  recoverDelivery(api,launch);await interveningAnswers(api,'voice');
  const repeated=await api.match('повтори последнюю команду',{origin:'voice'});
  noVolume(repeated);assert.equal(repeated.text,rejected.text);assert.equal(api.calls.length,2);
  assert.equal(api.memory.latestTurn('command').origin,'voice');
 });
}

// Consume only virtual budget at the network boundary; the production abort still uses real time.
async function heldAcknowledgement(launch,native={}){
 let acknowledge;
 const gate=new Promise(resolve=>{acknowledge=resolve});
 const api=await load(launch.state,undefined,200,false,{...launch.native,...native,earcon:'on',gate});
 const result=api.match(launch.phrase,{origin:'voice'});
 for(let i=0;i<12;i++)await Promise.resolve();
 assert.equal(api.calls.length,1,'the real matcher must enter exactly one launch POST');
 return {api,result,acknowledge};
}
for(const launch of launches){
 test(`matcher timer boundary: ${launch.entity} fresh readiness confirms during the final second and cancels its deadline`,async()=>{
  for(const elapsed of [3500,3999]){
   const {api,result,acknowledge}=await heldAcknowledgement(launch);
   api.advance(elapsed);acknowledge();
   const confirmed=await result;
   assert.equal(confirmed.text,null,'immediate fresh readiness before the four-second deadline must confirm');
   assert.deepEqual(Array.from(confirmed.quasarDirectives,d=>d.Name),['local_audio_file_play']);
   assert.equal(api.calls.length,1);assert.ok(api.reads.length>0);
   assert.deepEqual(api.timerState(),{pending:0,fired:0,elapsed},'successful observation must cancel the outstanding deadline');
   await api.idle();await api.idle();
   assert.deepEqual(api.timerState(),{pending:0,fired:0,elapsed},'cancelled deadline must not advance time or fire in the background');
  }
 });
 test(`matcher timer boundary: ${launch.entity} exhausted acknowledgement budget stays pending without native reads`,async()=>{
  for(const elapsed of [4000,4500]){
   const {api,result,acknowledge}=await heldAcknowledgement(launch);
   api.advance(elapsed);acknowledge();
   const pending=await result;
   assert.match(pending.text,/Команда отправлена.*пока не подтверждено/);
   assert.equal(pending.quasarDirectives.length,0);assert.equal(api.calls.length,1);assert.equal(api.reads.length,0);
   await api.idle();assert.deepEqual(api.timerState(),{pending:0,fired:0,elapsed});
  }
 });
 for(const mode of ['late','never']){
  test(`matcher timer boundary: ${launch.entity} ${mode} native readiness stays pending and leaves no active deadline`,async()=>{
   let release;
   const readGate=new Promise(resolve=>{release=resolve});
   const {api,result,acknowledge}=await heldAcknowledgement(launch,mode==='late'?{readGate}:{readMode:'never'});
   api.advance(3500);acknowledge();
   const pending=await result;
   assert.match(pending.text,/Команда отправлена.*пока не подтверждено/);
   assert.equal(pending.quasarDirectives.length,0);assert.equal(api.calls.length,1);assert.ok(api.reads.length>0);
   assert.deepEqual(api.timerState(),{pending:0,fired:1,elapsed:4000},'remaining observation deadline must fire exactly once');
   const recorded=api.memory.latestTurn('command');
   if(mode==='late')release();
   await api.idle();await api.idle();
   assert.equal(api.memory.latestTurn('command'),recorded,'late readiness must not retroactively confirm or record another turn');
   assert.deepEqual(api.timerState(),{pending:0,fired:1,elapsed:4000},'settled deadline must leave no background timer or clock advance');
   assert.equal(api.calls.length,1);
  });
 }
}

// Check the transport outside the matcher's intentionally broad uncertainty catch.
function assertTransportAbort(api,elapsed){
 assert.ok(elapsed>=2800&&elapsed<4200,'retain the original elapsed-time assertion');
 const observed=api.abortState();
 assert.equal(observed.abortEvents,1,'production abort event must fire');
 assert.equal(observed.watchdogFired,0,'fallback watchdog must not satisfy the production timeout assertion');
 assert.equal(observed.pendingWatchdogs,0,'transport watchdog must be cleared');
}
for(const launch of launches){
 test(`abort observation: ${launch.entity} rejects a non-aborting signal despite legacy elapsed/uncertainty checks`,async()=>{
  const api=await load(launch.state,undefined,200,false,{...launch.native,postMode:'timeout',nonAbortingSignal:true});
  const start=Date.now();const result=await api.match(launch.phrase,{origin:'voice'});const elapsed=Date.now()-start;
  assert.equal(result.text,'Доставка команды не подтверждена. Она могла выполниться.');
  assert.ok(elapsed>=2800&&elapsed<4200,'the old elapsed/uncertainty assertions accept the watchdog fallback');
  assert.deepEqual(api.abortState(),{abortEvents:0,watchdogFired:1,pendingWatchdogs:0});
  assert.throws(()=>assertTransportAbort(api,elapsed),/production abort event must fire/,'outside-catch assertions must reject the non-aborting mutant');
  assert.equal(api.calls.length,1);assert.equal(api.reads.length,0);
 });
 for(const [outcome,transport] of nonconfirmedRepeats){
  test(`mixed-origin launch barrier: ${launch.entity} ${outcome} supersedes only its selected launch`,async()=>{
   for(const [origin,answers] of [['voice',false],['voice',true],['text',false],['text',true]]){
    const repeatOrigin=origin==='voice'?'text':'voice';
    const api=await load(launch.state,undefined,200,false,{...launch.native,earcon:'on'});
    assert.equal((await api.match(launch.phrase,{origin})).text,null);
    const selected=api.memory.latestTurn('command');
    Object.assign(api.transport,transport);if(transport.state!==undefined)api.state.state=transport.state;
    const failed=await api.match('повтори последнюю команду',{origin:repeatOrigin});
    assert.equal(typeof failed.text,'string');assert.equal(api.calls.length,2);
    recoverDelivery(api,launch);
    if(answers)await interveningAnswers(api,origin);
    else {
     const plain=await api.match('повтори',{origin:repeatOrigin});
     assert.equal(api.calls.length,2,'mixed-origin outcome must prevent a third launch POST');assert.equal(plain.text,failed.text);
    }
    for(const laterOrigin of ['voice','text']){
     const repeated=await api.match('повтори последнюю команду',{origin:laterOrigin});
     assert.equal(api.calls.length,2,'mixed-origin outcome must prevent a third launch POST');
     noVolume(repeated);assert.equal(repeated.text,failed.text);assert.equal(repeated.quasarDirectives.length,0);
    }
    const barrier=api.memory.latestTurn('command');
    assert.notEqual(barrier,selected);assert.equal(barrier.origin,origin);
    assert.equal(barrier.heard,launch.phrase);assert.equal(barrier.action.resolved.type,'say');
    assert.equal(selected.action.resolved.type,'brain','selected record must not be mutated');
    const repeat=await api.match('повтори последнюю команду',{origin:repeatOrigin});
    assert.equal(repeat.text,failed.text);assert.equal(api.memory.latestTurn('command'),barrier);assert.equal(api.calls.length,2);
   }
  });
 }
 test(`mixed-origin concurrent outcome: ${launch.entity} cannot mask a newer unrelated voice command`,async()=>{
  for(const origin of ['voice','text'])for(const repeatOrigin of ['voice','text'])for(const [,transport] of nonconfirmedRepeats){
   const api=await load(launch.state,undefined,200,false,{...launch.native});
   await api.match(launch.phrase,{origin});
   let release;api.transport.gate=new Promise(resolve=>{release=resolve});
   Object.assign(api.transport,transport);if(transport.state!==undefined)api.state.state=transport.state;
   const repeating=api.match('повтори последнюю команду',{origin:repeatOrigin});
   for(let i=0;i<12;i++)await Promise.resolve();assert.equal(api.calls.length,2);
   await priorVolume(api,'voice');const newer=api.memory.latestTurn('command');
   release();const failed=await repeating;assert.equal(typeof failed.text,'string');
   assert.equal(api.memory.latestTurn('command'),newer,'late outcome must not supersede a different selected command');
   assert.equal(api.memory.latestTurn('any'),newer,'late text/voice outcome must not mask the newer voice command');
   const repeated=await api.match('повтори последнюю команду',{origin:'text',speakerLevel:4});
   assert.ok(repeated.quasarDirectives.some(d=>/^sound_/.test(d.Name)));assert.equal(api.calls.length,2);
  }
 });
 test(`mixed-origin replacement: ${launch.entity} keeps ordinary voice preference after a newer command`,async()=>{
  for(const origin of ['voice','text']){
   const api=await load(launch.state,undefined,200,false,{...launch.native});
   await api.match(launch.phrase,{origin});api.transport.postMode='response-lost';
   await api.match('повтори',{origin:origin==='voice'?'text':'voice'});
   await priorVolume(api,'voice');const volume=api.memory.latestTurn('command');
   await api.match('2 + 2',{origin:'text'});
   const repeated=await api.match('повтори последнюю команду',{origin:'text',speakerLevel:4});
   assert.ok(repeated.quasarDirectives.some(d=>/^sound_/.test(d.Name)));assert.equal(api.memory.latestTurn('command'),volume);assert.equal(api.calls.length,2);
   recoverDelivery(api,launch);assert.equal((await api.match(launch.phrase,{origin:'voice'})).text,null);
   assert.equal((await api.match('повтори последнюю команду',{origin:'text'})).text,null);assert.equal(api.calls.length,4);
  }
 });
 test(`mixed-origin lifetime: ${launch.entity} retains normal expiry and bounded eviction`,async()=>{
  for(const mode of ['expiry','eviction'])for(const origin of ['voice','text']){
   const api=await load(launch.state,undefined,200,false,{...launch.native});
   await api.match(launch.phrase,{origin});api.transport.postMode='response-lost';
   await api.match('повтори',{origin:origin==='voice'?'text':'voice'});
   if(mode==='expiry')api.advance(api.memory.REPEAT_TTL_MS+1);
   else for(let i=0;i<8;i++)await api.match('2 + 2',{origin});
   assert.equal(api.memory.latestTurn('command'),null);assert.equal(await api.match('повтори последнюю команду',{origin}),null);assert.equal(api.calls.length,2);
  }
 });
}
for(const [label,args,status] of [['help',['--help'],0],['invalid',['--invalid-memory5-option'],2]]){
 test(`overlay CLI completion log: ${label} preserves process status ${status}`,()=>{
  const script=new URL('../prepare_overlay.py',import.meta.url);
  const result=spawnSync('python3',[script.pathname,...args],{encoding:'utf8',timeout:10000});
  assert.equal(result.status,status);const text=result.stdout+result.stderr;
  const log=text.match(/startup log=(\/tmp\/aisis-tv-app-overlay-[^\s]+\/execution.log)/)?.[1];assert.ok(log);
  try{
   const content=fs.readFileSync(log,'utf8');
   assert.match(content,new RegExp('completion exit='+status+' '),'automatic log must preserve argparse SystemExit status');
   assert.equal(fs.statSync(log).mode&0o777,0o600);
  }finally{fs.rmSync(new URL('.', 'file://'+log),{recursive:true,force:true})}
 });
}
