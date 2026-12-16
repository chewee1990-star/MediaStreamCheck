const $=id=>document.getElementById(id);
let config={},rows=[],sortKey='',sortDir=1,view='table',selected=new Set();
let libraryKind='video';
const filters={streaming:false,review:false,duplicates:false};
function scanLabel(){return {video:'Scan Library',music:'Scan Music Library',audiobook:'Scan Audiobooks',comic:'Scan Comics'}[libraryKind]||'Scan Library';}
function fmtDuration(sec){sec=Math.round(sec||0);if(!sec)return '—';const h=Math.floor(sec/3600),m=Math.floor(sec%3600/60),s=sec%60;return h?`${h}:${String(m).padStart(2,'0')}:${String(s).padStart(2,'0')}`:`${m}:${String(s).padStart(2,'0')}`;}
function providerPills(r,confirmedOnly=true){const list=r.music_providers||r.audio_providers||r.comic_providers||r.providers_list||[];
  if(list.length)return list.filter(p=>!confirmedOnly||p.status==='found').map(p=>`<span class="pill ${p.status==='found'?'stream':''}" title="${esc(p.status)}">${esc(p.name)}${p.status!=='found'?' ↗':''}</span>`).join('');
  return (r.provider_names||[]).map(n=>`<span class="pill stream">${esc(n)}</span>`).join('');}
function bindSortHeaders(){document.querySelectorAll('#resultsHead th[data-s]').forEach(th=>th.onclick=()=>{const k=th.dataset.s;sortDir=sortKey===k?-sortDir:1;sortKey=k;renderTable();});}
function renderHead(){const h=$('resultsHead');const heads={
 video:[['matched','Title'],['type','Type'],['providers','Streaming'],['resolution','Quality'],['change','Change'],['filepath','File']],
 music:[['matched','Track'],['artist','Artist'],['album','Album'],['providers','Platforms'],['duration_sec','Duration'],['filepath','File']],
 audiobook:[['matched','Book'],['author','Author'],['series','Series'],['providers','Platforms'],['duration_sec','Runtime'],['filepath','Book folder / file']],
 comic:[['matched','Issue'],['series','Series'],['publisher','Publisher'],['providers','Platforms'],['page_count','Pages'],['filepath','File']]}[libraryKind];
 h.innerHTML='<tr>'+heads.map(x=>`<th data-s="${x[0]}">${x[1]}</th>`).join('')+'</tr>';bindSortHeaders();}
function applyLibraryKind(reload=true){const k=libraryKind;
 $('musicCard').style.display=k==='music'?'block':'none';
 $('audiobookCard').style.display=k==='audiobook'?'block':'none';
 $('comicCard').style.display=k==='comic'?'block':'none';
 $('tmdbCard').style.display=k==='video'?'block':'none';
 $('optimizeBtn').style.display=k==='comic'?'none':'inline-block';
 $('showsBtn').textContent={video:'Shows',music:'Albums',audiobook:'Authors',comic:'Series'}[k];
 $('scanBtn').textContent=scanLabel();
 $('libraryHint').textContent={video:'Scan films and TV programmes against TMDb.',music:'Scan audio files against Spotify, YouTube Music, Deezer, Apple Music and MusicBrainz.',audiobook:'One row per book — chapter files in a folder are grouped. Checks Audible, Spotify, Apple Books, Kindle and Kobo.',comic:'Scan CBZ/CBR/PDF/EPUB comics. Checks Kindle/comiXology, Google Play Books and Kobo.'}[k];
 const types={video:['All','TV','Film'],music:['All','Music'],audiobook:['All','Audiobook'],comic:['All','Comic']}[k];
 $('typeFilter').innerHTML=types.map(t=>`<option>${t}</option>`).join('');
 renderHead();renderPrices();
 if(reload)loadResults();}
async function api(path,opts={}){const r=await fetch(path,opts);if(!r.ok)throw new Error((await r.text())||r.statusText);return r.json();}
function esc(s){return String(s??'').replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));}
function toast(m){const t=$('toast');t.textContent=m;t.style.display='block';clearTimeout(t._t);t._t=setTimeout(()=>t.style.display='none',2600);}
async function loadConfig(){
  config=await api('/api/config');
  for(const [id,key] of Object.entries({source:'source',folder:'folder',apiKey:'api_key',region:'region',
    workers:'workers',exclude:'exclude_keywords',currency:'currency',budget:'budget',maxServices:'optimizer_max_services',
    omdbKey:'omdb_key',reviewThreshold:'review_threshold',thetvdbKey:'thetvdb_key',traktId:'trakt_client_id',
    osKey:'opensubtitles_key',reqPerMin:'requests_per_minute',libraryKind:'library_kind',
    spotifyId:'spotify_client_id',spotifySecret:'spotify_client_secret',spotifyMarket:'spotify_market',
    youtubeKey:'youtube_api_key',comicvineKey:'comicvine_key'})) $(id).value=config[key]??$(id).value;
  $('source').value=config.source||'Folder';$('region').value=config.region||'GB';$('workers').value=String(config.workers||4);
  $('offline').checked=!!config.offline;$('enrich').checked=config.enrich_details!==false;
  $('tvmaze').checked=config.use_tvmaze!==false;$('anilist').checked=!!config.use_anilist;
  $('anidb').checked=!!config.use_anidb;$('imdbOffline').checked=config.use_imdb_offline!==false;
  libraryKind=['video','music','audiobook','comic'].includes(config.library_kind)?config.library_kind:'video';
  $('libraryKind').value=libraryKind;$('spotifyMarket').value=config.spotify_market||config.region||'GB';
  $('useSpotify').checked=config.use_spotify!==false;$('useYTMusic').checked=config.use_youtube_music!==false;
  $('useDeezer').checked=config.use_deezer!==false;$('useAppleMusic').checked=config.use_apple_music!==false;
  $('useMusicBrainz').checked=config.use_musicbrainz!==false;
  $('checkAudible').checked=config.check_audible!==false;$('checkSpotifyAB').checked=config.check_spotify_audiobooks!==false;
  $('checkAppleBooks').checked=config.check_apple_books!==false;$('checkGoogleBooks').checked=config.check_google_books!==false;
  $('checkKindle').checked=config.check_kindle!==false;$('checkKobo').checked=config.check_kobo!==false;
  $('checkKindleComics').checked=config.check_kindle_comics!==false;$('checkGooglePlayBooks').checked=config.check_google_play_books!==false;
  $('checkKoboComics').checked=config.check_kobo_comics!==false;
  document.documentElement.dataset.theme=config.theme||'Dark';$('themeBtn').textContent=(config.theme||'Dark')==='Dark'?'☀':'☾';
  renderPrices();
}
function collectConfig(){return {
  library_kind:$('libraryKind').value,
  spotify_client_id:$('spotifyId').value,spotify_client_secret:$('spotifySecret').value,spotify_market:$('spotifyMarket').value,
  youtube_api_key:$('youtubeKey').value,use_spotify:$('useSpotify').checked,use_youtube_music:$('useYTMusic').checked,
  use_deezer:$('useDeezer').checked,use_apple_music:$('useAppleMusic').checked,use_musicbrainz:$('useMusicBrainz').checked,
  check_audible:$('checkAudible').checked,check_spotify_audiobooks:$('checkSpotifyAB').checked,
  check_apple_books:$('checkAppleBooks').checked,check_google_books:$('checkGoogleBooks').checked,
  check_kindle:$('checkKindle').checked,check_kobo:$('checkKobo').checked,
  check_kindle_comics:$('checkKindleComics').checked,check_google_play_books:$('checkGooglePlayBooks').checked,
  check_kobo_comics:$('checkKoboComics').checked,comicvine_key:$('comicvineKey').value,
  source:$('source').value,folder:$('folder').value,api_key:$('apiKey').value,region:$('region').value,
  workers:parseInt($('workers').value),exclude_keywords:$('exclude').value,offline:$('offline').checked,
  enrich_details:$('enrich').checked,use_tvmaze:$('tvmaze').checked,use_anilist:$('anilist').checked,
  use_anidb:$('anidb').checked,use_imdb_offline:$('imdbOffline').checked,
  omdb_key:$('omdbKey').value,thetvdb_key:$('thetvdbKey').value,trakt_client_id:$('traktId').value,
  opensubtitles_key:$('osKey').value,requests_per_minute:parseInt($('reqPerMin').value||60),
  review_threshold:parseInt($('reviewThreshold').value||70),
  currency:$('currency').value,budget:$('budget').value,optimizer_max_services:parseInt($('maxServices').value),
  service_prices:collectPrices(),must_keep_services:mustKeep(),theme:document.documentElement.dataset.theme,
  server:config.server||{}
};}
async function saveConfig(){await api('/api/config',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(collectConfig())});}
function collectPrices(){const o={};document.querySelectorAll('[data-price]').forEach(i=>{if(i.value)o[i.dataset.price]=parseFloat(i.value)||0;});return o;}
function mustKeep(){return [...document.querySelectorAll('[data-must].active')].map(b=>b.dataset.must);}
function renderPrices(){const w=$('priceRows');const svc=[...new Set(rows.flatMap(r=>r.streaming_names||[]))].sort();
  w.innerHTML='<div class="muted" style="font-size:11px;margin:8px 0 4px">Monthly prices</div>'+
   svc.map(s=>`<div class="row"><label>${esc(s)}</label><input type="text" data-price="${esc(s)}" value="${config.service_prices?.[s]??''}" placeholder="0.00"></div>`).join('')+
   '<div class="muted" style="font-size:11px;margin:8px 0 4px">Must-keep</div><div class="chips">'+
   svc.map(s=>`<button class="chip ${(config.must_keep_services||[]).includes(s)?'active':''}" data-must="${esc(s)}">${esc(s)}</button>`).join('')+'</div>';
  w.querySelectorAll('[data-must]').forEach(b=>b.onclick=()=>b.classList.toggle('active'));}
async function loadResults(){
  const p=new URLSearchParams(),s=$('search').value.trim();if(s)p.set('search',s);
  p.set('library',libraryKind);p.set('type',$('typeFilter').value);p.set('service',$('serviceFilter').value);
  if(filters.streaming)p.set('streaming','1');if(filters.review)p.set('review','1');if(filters.duplicates)p.set('duplicates','1');
  rows=await api('/api/results?'+p);renderTable();renderGrid();$('counts').textContent=`${rows.length} shown`;
  $('confirmBtn').style.display=filters.review?'inline-block':'none';selected.clear();}
function renderTable(){const b=$('resultsBody');let sorted=[...rows];
  if(sortKey)sorted.sort((a,c)=>String(a[sortKey]||'').localeCompare(String(c[sortKey]||''))*sortDir);
  b.innerHTML=sorted.map(r=>{const names=providerPills(r);
    const flags=(r.needs_review?'<span class="pill review">needs review</span>':'')+(r.duplicate?'<span class="pill">duplicate</span>':'');
    const chk=filters.review?`<input type="checkbox" data-pick="${esc(r.filepath)}" ${selected.has(r.filepath)?'checked':''}>`:'';
    const idx=rows.indexOf(r);
    const attrs=`tabindex="0" aria-label="Details for ${esc(r.matched||r.title)}" onclick="detail(${idx})" ondblclick="openRow(${idx})" onkeydown="if(event.key==='Enter')detail(${idx})"`;
    if(libraryKind==='music')return `<tr ${attrs}><td>${chk}<b>${esc(r.matched||r.title)}</b><br><span class="muted" style="font-size:11px">${esc(r.year||'')} ${esc(r.genre||'')}</span><br>${flags}</td><td>${esc(r.artist||'—')}</td><td>${esc(r.album||'—')}</td><td>${names||'<span class="muted">—</span>'}</td><td>${fmtDuration(r.duration_sec)} <span class="muted">${esc(r.codec||'')}</span></td><td class="muted" style="max-width:240px;overflow:hidden;text-overflow:ellipsis;white-space:nowrap">${esc(r.filepath)}</td></tr>`;
    if(libraryKind==='audiobook')return `<tr ${attrs}><td>${chk}<b>${esc(r.matched||r.title)}</b><br><span class="muted" style="font-size:11px">${esc(r.year||'')} · ${esc(r.chapters||0)} chapters · ${esc(r.change||'')}</span><br>${flags}</td><td>${esc(r.author||'—')}</td><td>${esc(r.series||'—')} ${esc(r.series_index?'#'+r.series_index:'')}</td><td>${names||'<span class="muted">—</span>'}</td><td>${fmtDuration(r.duration_sec)}</td><td class="muted" style="max-width:240px;overflow:hidden;text-overflow:ellipsis;white-space:nowrap">${esc(r.filepath)}</td></tr>`;
    if(libraryKind==='comic')return `<tr ${attrs}><td>${chk}<b>${esc(r.matched||r.title)}</b><br><span class="muted" style="font-size:11px">${esc(r.year||'')} ${esc(r.change||'')}</span><br>${flags}</td><td>${esc(r.series||'—')}</td><td>${esc(r.publisher||'—')}</td><td>${names||'<span class="muted">—</span>'}</td><td>${esc(r.page_count||0)} pages <span class="muted">${esc(r.codec||'')}</span></td><td class="muted" style="max-width:240px;overflow:hidden;text-overflow:ellipsis;white-space:nowrap">${esc(r.filepath)}</td></tr>`;
    return `<tr ${attrs}><td>${chk}<b>${esc(r.matched||r.title)}</b><br><span class="muted" style="font-size:11px">${esc(r.year||'')} ${esc((r.genres||[]).join(', '))}</span><br>${flags}</td><td>${esc(r.type)}</td><td>${names||'<span class="muted">—</span>'}</td><td>${esc(r.resolution||'—')} <span class="muted">${esc(r.codec||'')}</span></td><td>${esc(r.change||'')}</td><td class="muted" style="max-width:240px;overflow:hidden;text-overflow:ellipsis;white-space:nowrap">${esc(r.filepath)}</td></tr>`;}).join('');
  $('empty').style.display=rows.length?'none':'block';
  $('empty').innerHTML=rows.length?'':({video:'No results yet — choose a folder and press <b>Scan Library</b>.',music:'No music yet — choose a music folder and press <b>Scan Music Library</b>.',audiobook:'No audiobooks yet — choose a folder and press <b>Scan Audiobooks</b>.',comic:'No comics yet — choose a comics folder and press <b>Scan Comics</b>.'}[libraryKind]);
  b.querySelectorAll('[data-pick]').forEach(c=>c.onclick=e=>{e.stopPropagation();const p=c.dataset.pick;c.checked?selected.add(p):selected.delete(p);});}
function renderGrid(){const g=$('gridView');
  g.innerHTML=rows.map(r=>{const idx=rows.indexOf(r);
    const artwork=r.artwork_url||(r.poster_path?'https://image.tmdb.org/t/p/w342'+r.poster_path:'');
    const sub=libraryKind==='music'?`${esc(r.artist||'')} · ${fmtDuration(r.duration_sec)}`
      :libraryKind==='audiobook'?`${esc(r.author||'')} · ${fmtDuration(r.duration_sec)}`
      :libraryKind==='comic'?`${esc(r.publisher||'')} · ${esc(r.page_count||0)} pages`
      :`${esc(r.type)} · ${esc(r.resolution||'')}`;
    return `<div class="tile" role="button" tabindex="0" aria-label="Details for ${esc(r.matched||r.title)}" onclick="detail(${idx})" onkeydown="if(event.key==='Enter'||event.key===' '){event.preventDefault();detail(${idx})}" >${artwork?`<img loading="lazy" src="${esc(artwork)}" alt="">`:'<div style="aspect-ratio:2/3;display:flex;align-items:center;justify-content:center;color:var(--muted);font-size:28px">◈</div>'}<div><b>${esc(r.matched||r.title)}</b><br><span class="muted">${sub}</span>${r.needs_review?'<span class="pill review">review</span>':''}</div></div>`;}).join('');}
function setView(v){view=v;$('resultsView').style.display=v==='table'?'block':'none';$('gridView').style.display=v==='grid'?'grid':'none';
  $('tableBtn').classList.toggle('primary',v==='table');$('gridBtn').classList.toggle('primary',v==='grid');}
function providerLinks(r){const list=r.music_providers||r.audio_providers||r.comic_providers||r.providers_list||[];
  if(!list.length)return '';
  return `<h3 style="color:var(--primary);font-size:12px;margin-top:14px">PLATFORMS</h3>`+list.map(p=>`<div style="display:flex;justify-content:space-between;gap:10px;align-items:center;margin:6px 0"><span>${esc(p.name)} <span class="muted" style="font-size:11px">${esc(p.status)}${p.confidence!=null?' · '+esc(p.confidence)+'%':''}</span></span>${p.url?`<button class="btn sm" onclick="openTarget('${esc(p.url)}','url')">Open ${esc(p.name)}</button>`:'<span class="muted">—</span>'}</div>`).join('');}
function detailMusic(r,i){const artwork=r.artwork_url||(r.poster_path?'https://image.tmdb.org/t/p/w342'+r.poster_path:'');
 showModal('Track details',`<div class="grid2"><div><h2>${esc(r.title||r.matched)}</h2>
 <p class="muted">${esc(r.artist||'')} · ${esc(r.album||'')} · ${esc(r.year||'')}</p>
 <p><b>Track:</b> ${esc(r.track_no||'—')}${r.disc_no?' · Disc '+esc(r.disc_no):''} · <b>Duration:</b> ${fmtDuration(r.duration_sec)} · <b>Quality:</b> ${esc(r.codec||'—')}</p>
 <p><b>Genre:</b> ${esc(r.genre||'—')} · <b>ISRC:</b> ${esc(r.isrc||'—')}</p>
 <p><b>Confidence:</b> ${esc(r.match_confidence||0)}% ${r.needs_review?'<span class="pill review">needs review</span>':''}</p>
 ${r.match_explanation?`<details><summary style="cursor:pointer;color:var(--primary)">Why this match</summary><pre>${esc(JSON.stringify(r.match_explanation,null,2))}</pre></details>`:''}
 ${providerLinks(r)}
 ${r.preview_url?`<h3 style="color:var(--primary);font-size:12px;margin-top:14px">PREVIEW</h3><audio controls src="${esc(r.preview_url)}" style="width:100%"></audio>`:''}
 <div style="display:flex;gap:8px;flex-wrap:wrap;margin-top:12px">
  <button class="btn sm" onclick="openTarget('${esc(r.filepath)}','file')">Play file</button>
  <button class="btn sm" onclick="rematch('${esc(r.filepath)}','${esc(r.title)}','Music','${esc(r.artist||'')}')">Re-match</button>
 </div></div><div>${artwork?`<img src="${esc(artwork)}" alt="" style="width:100%;border-radius:12px">`:'<p class="muted">No artwork</p>'}<pre>${esc(r.filepath)}</pre></div></div>`);}
function detailAudiobook(r,i){const artwork=r.artwork_url||'';
 showModal('Audiobook details',`<div class="grid2"><div><h2>${esc(r.title||r.matched)}</h2>
 <p class="muted">${esc(r.author||'')} · ${esc(r.narrator?'narrated by '+r.narrator:'')} · ${esc(r.year||'')}</p>
 <p>${esc(r.overview||'')}</p>
 <p><b>Series:</b> ${esc(r.series||'—')} ${esc(r.series_index?'#'+r.series_index:'')} · <b>Publisher:</b> ${esc(r.publisher||'—')}</p>
 <p><b>Chapters:</b> ${esc(r.chapters||0)} · <b>Runtime:</b> ${fmtDuration(r.duration_sec)} · <b>ISBN:</b> ${esc(r.isbn||'—')} · <b>ASIN:</b> ${esc(r.asin||'—')}</p>
 ${r.chapter_gaps&&r.chapter_gaps.length?`<p><span class="pill review">missing chapter numbers: ${esc(r.chapter_gaps.join(', '))}</span></p>`:''}
 <p><b>Confidence:</b> ${esc(r.match_confidence||0)}% ${r.needs_review?'<span class="pill review">needs review</span>':''}</p>
 ${r.match_explanation?`<details><summary style="cursor:pointer;color:var(--primary)">Why this match</summary><pre>${esc(JSON.stringify(r.match_explanation,null,2))}</pre></details>`:''}
 ${providerLinks(r)}
 <div style="display:flex;gap:8px;flex-wrap:wrap;margin-top:12px">
  <button class="btn sm" onclick="openTarget('${esc(r.filepath)}','folder')">Open book folder</button>
  <button class="btn sm" onclick="rematch('${esc(r.filepath)}','${esc(r.title)}','Audiobook','${esc(r.author||'')}')">Re-match</button>
 </div>
 ${(r.book_files&&r.book_files.length)?`<details style="margin-top:12px"><summary style="cursor:pointer;color:var(--primary)">Chapter files (${r.book_files.length})</summary><pre>${esc(r.book_files.slice(0,40).map(p=>p.split(/[\\\\\/]/).pop()).join('\n'))}</pre></details>`:''}
 </div><div>${artwork?`<img src="${esc(artwork)}" alt="" style="width:100%;border-radius:12px">`:'<p class="muted">No cover</p>'}<pre>${esc(r.filepath)}</pre></div></div>`);}
function detailComic(r,i){const artwork=r.artwork_url||'';
 showModal('Comic details',`<div class="grid2"><div><h2>${esc(r.matched||r.title)}</h2>
 <p class="muted">${esc(r.series||'')} · ${esc(r.year||'')}</p>
 <p><b>Writer:</b> ${esc(r.writer||'—')} · <b>Penciller:</b> ${esc(r.penciller||'—')}</p>
 <p><b>Publisher:</b> ${esc(r.publisher||'—')} · <b>Format:</b> ${esc(r.codec||'—')} · <b>Pages:</b> ${esc(r.page_count||0)}</p>
 <p><b>Volume:</b> ${esc(r.volume||'—')} · <b>Genre:</b> ${esc(r.genre||'—')} · <b>ISBN:</b> ${esc(r.isbn||'—')}</p>
 <p><b>Confidence:</b> ${esc(r.match_confidence||0)}% ${r.needs_review?'<span class="pill review">needs review</span>':''}</p>
 ${r.match_explanation?`<details><summary style="cursor:pointer;color:var(--primary)">Why this match</summary><pre>${esc(JSON.stringify(r.match_explanation,null,2))}</pre></details>`:''}
 ${providerLinks(r)}
 <div style="display:flex;gap:8px;flex-wrap:wrap;margin-top:12px">
  <button class="btn sm" onclick="openTarget('${esc(r.filepath)}','file')">Open file</button>
  <button class="btn sm" onclick="rematch('${esc(r.filepath)}','${esc(r.series||r.title)}','Comic','')">Re-match</button>
 </div></div><div>${artwork?`<img src="${esc(artwork)}" alt="" style="width:100%;border-radius:12px;object-fit:cover">`:'<p class="muted">No cover</p>'}<pre>${esc(r.filepath)}</pre></div></div>`);}
function detail(i){const r=rows[i];if(!r)return;
 if(libraryKind==='music')return detailMusic(r,i);
 if(libraryKind==='audiobook')return detailAudiobook(r,i);
 if(libraryKind==='comic')return detailComic(r,i);
 showModal('Details',`<div class="grid2"><div><h2>${esc(r.matched||r.title)}</h2>
  <p class="muted">${esc(r.year||'')} · ${esc(r.type)} · ${esc((r.genres||[]).join(', '))}</p><p>${esc(r.overview||'')}</p>
  <p><b>Providers:</b> ${(r.provider_names||[]).map(esc).join(', ')||'—'}</p>
  <p><b>Cert:</b> ${esc(r.certification||'—')} · <b>Runtime:</b> ${esc(r.runtime||'—')} min</p>
  <p><b>Confidence:</b> ${esc(r.match_confidence||0)}% ${r.needs_review?'<span class="pill review">needs review</span>':''} <span class="muted">${esc(r.source||'')}</span></p>
  ${r.match_explanation?`<details><summary style="cursor:pointer;color:var(--primary)">Why this match</summary><pre>${esc(JSON.stringify(r.match_explanation,null,2))}</pre></details>`:''}
  <div style="display:flex;gap:8px;flex-wrap:wrap;margin-top:12px">
   <button class="btn sm" onclick="openRow(${i})">Open availability</button>
   <button class="btn sm" onclick="openTarget('${esc(r.filepath)}','file')">Play file</button>
   <button class="btn sm" onclick="rematch('${esc(r.filepath)}','${esc(r.title)}','${esc(r.type)}')">Re-match</button>
   ${r.trailer_key?`<button class="btn sm" onclick="openTarget('https://www.youtube.com/watch?v=${esc(r.trailer_key)}','url')">Trailer</button>`:''}
  </div></div><div>${r.poster_path?`<img src="https://image.tmdb.org/t/p/w342${esc(r.poster_path)}" style="width:100%;border-radius:12px">`:'<p class="muted">No poster</p>'}<pre>${esc(r.filepath)}</pre></div></div>`);}
function openRow(i){if(rows[i]?.url)openTarget(rows[i].url,'url');else toast('No availability link');}
function openTarget(target,kind){api('/api/open',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({target,kind})}).then(()=>toast('Opened')).catch(e=>toast(e.message));}
async function rematch(p,t,ty,artist=''){const r=await api('/api/rematch',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({filepath:p,title:t,type:ty,artist:artist,library:libraryKind})});toast(r.message||('Matched: '+r.matched));closeModal();loadResults();}
function showModal(title,html){$('modal').innerHTML=`<div class="head"><h2>${esc(title)}</h2><button class="btn sm ghost" aria-label="Close dialog" onclick="closeModal()">✕</button></div>`+html;
 $('modal').querySelectorAll('.row').forEach(row=>{const l=row.querySelector('label'),c=row.querySelector('input,select');if(l&&c&&!c.getAttribute('aria-label'))c.setAttribute('aria-label',l.textContent.trim());});
 $('overlay').style.display='flex';}
function closeModal(){$('overlay').style.display='none';}$('overlay').onclick=e=>{if(e.target===$('overlay'))closeModal();};
async function showOptimizer(){await saveConfig();const d=await api('/api/optimizer?library='+libraryKind);
 showModal('Subscription optimizer',`<p class="muted">${d.streaming} streaming titles · ${d.currency}${d.cost.toFixed(2)}/mo · covers ${d.covered} (${d.percent.toFixed(1)}%)</p>
 <h3 style="color:var(--primary);font-size:12px">RECOMMENDED</h3>${d.picks.map((p,i)=>`<div class="stat" style="margin-bottom:8px"><b>${i+1}. ${esc(p.name)}</b> +${p.gain} titles · ${d.currency}${p.price.toFixed(2)}/mo</div>`).join('')||'<p class="muted">None</p>'}
 <h3 style="color:var(--primary);font-size:12px;margin-top:16px">CANCEL IMPACT</h3>${d.cancel.map(c=>`<p>${esc(c.name)} — lose <b>${c.exclusive}</b> unique titles; save <b>${d.currency}${c.price.toFixed(2)}</b>/mo</p>`).join('')}
 <h3 style="color:var(--primary);font-size:12px;margin-top:16px">BEST VALUE</h3>${d.services.map(s=>`<p>${esc(s.name)} — ${s.count} titles · ${d.currency}${s.price.toFixed(2)}/mo · <b>${d.currency}${s.cost_per.toFixed(3)}/title</b></p>`).join('')}`);}
async function showShows(){
 if(libraryKind!=='video'){
   const d=await api('/api/shows?library='+libraryKind);window._groups=d;
   const titles={music:['Albums','Album','Artist','Tracks','Runtime','Streaming','Platforms'],
     audiobook:['Authors','Author','Series','Books','Runtime','Streaming','Platforms'],
     comic:['Series','Series','Publisher','Issues','Years','On a platform','Platforms']}[libraryKind];
   showModal(titles[0], d.length?`<table><thead><tr><th>${titles[1]}</th><th>${titles[2]}</th><th>${titles[3]}</th><th>${titles[4]}</th><th>${titles[5]}</th><th>${titles[6]}</th><th></th></tr></thead><tbody>`+
     d.map((s,i)=>`<tr><td><b>${esc(s.title)}</b></td><td>${esc(s.subtitle||'—')}</td><td>${s.files}</td><td>${libraryKind==='comic'?esc((s.years||[]).join(', ')||'—'):esc(s.duration_hours||0)+' h'}</td><td>${s.streaming?'Yes':'No'}</td><td>${(s.providers||[]).map(esc).join(', ')}</td><td>${libraryKind==='music'?`<button class="btn sm" onclick="checkMissingTracks(${i})">Missing tracks</button>`:''}</td></tr><tr id="grp${i}" style="display:none"><td colspan="7"><pre id="grpText${i}">Loading…</pre></td></tr>`).join('')+'</tbody></table>':'<p class="muted">No items yet — run a scan first.</p>');
   return;
 }
 const d=await api('/api/shows');showModal('Shows',d.length?`<table><thead><tr><th>Show</th><th>Type</th><th>Files</th><th>Seasons</th><th>Episodes</th><th>Streaming</th><th>Providers</th><th></th></tr></thead><tbody>`+d.map((s,i)=>`<tr><td><b>${esc(s.title)}</b></td><td>${esc(s.type)}</td><td>${s.files}</td><td>${s.seasons.join(', ')||'—'}</td><td>${s.episodes}</td><td>${s.streaming?'Yes':'No'}</td><td>${s.providers.map(esc).join(', ')}</td><td>${s.type==='TV'?`<button class="btn sm" onclick="checkMissing(${i})">Missing episodes</button>`:''}</td></tr><tr id="eps${i}" style="display:none"><td colspan="8"><pre id="epsText${i}">Loading…</pre></td></tr>`).join('')+'</tbody></table>':'<p class="muted">No shows yet.</p>');window._shows=d;}
function normKey(s){return String(s||'').toLowerCase().replace(/[^a-z0-9]+/g,' ').trim();}
async function checkMissingTracks(i){const s=window._groups[i];const box=$('grp'+i),txt=$('grpText'+i);box.style.display='table-row';txt.textContent='Loading…';
 const q=new URLSearchParams({album:s.title,artist:s.subtitle||''});
 try{const d=await api('/api/albums/tracks?'+q);if(!d.tracks?.length){txt.textContent=d.error||'No tracklist found.';return;}
  const owned=new Set((s.owned||[]).map(normKey));
  txt.textContent=(d.source?d.source+' · ':'')+d.tracks.map(t=>{const label=`${t.number} ${t.title}`;return `${owned.has(normKey(t.title))?'✓ owned':'✗ MISSING'}  ${label}  (${fmtDuration(t.duration_sec)})`;}).join('\n');}
 catch(e){txt.textContent='Error: '+e.message;}}
async function checkMissing(i){const s=window._shows[i];const box=$('eps'+i),txt=$('epsText'+i);box.style.display='table-row';txt.textContent='Loading…';
 const q=new URLSearchParams({title:s.title});if(s.seasons?.length)q.set('season',String(s.seasons[0]));
 try{const d=await api('/api/shows/episodes?'+q);if(!d.episodes?.length){txt.textContent=d.error||'No episode data found.';return;}
  const owned=new Set(s.owned||[]);
  txt.textContent=d.episodes.map(e=>{const label=`S${String(e.season).padStart(2,'0')}E${String(e.number).padStart(2,'0')}`;return `${owned.has(label)?'✓ owned':'✗ MISSING'}  ${label}  ${e.name}  (${e.airdate})`;}).join('\n');}
 catch(e){txt.textContent='Error: '+e.message;}}
async function showHealth(){const d=await api('/api/health?library='+libraryKind);const pages=rows.reduce((a,r)=>a+(r.page_count||0),0);
 const stats=[['Titles',d.total],['On streaming',`${d.streaming} (${(d.streaming/(d.total||1)*100).toFixed(1)}%)`],['Unmatched',`${d.unmatched} (${(d.unmatched/(d.total||1)*100).toFixed(1)}%)`],['Needs review',d.review],['Duplicate files',`${d.duplicates} in ${d.groups} groups`],['Reclaimable',d.reclaim_gb.toFixed(2)+' GB'],['Total size',d.size_gb.toFixed(2)+' GB'],[libraryKind==='comic'?'Pages':'Runtime',libraryKind==='comic'?pages:d.hours.toFixed(1)+' h'],['Cache entries',d.cache_entries],['Cache written',d.cache_age]];
 const mix=(label,obj)=>`<h3 style="color:var(--primary);font-size:12px;letter-spacing:.1em;margin-top:16px">${esc(label||'MIX')}</h3><pre>${Object.entries(obj||{}).sort((a,b)=>b[1]-a[1]).map(x=>`${x[0].padEnd(12)} ${x[1]}`).join('\n')||'—'}</pre>`;
 showModal('Library health',`<div class="grid2">${stats.map(s=>`<div class="stat"><div class="big">${esc(s[1])}</div><div class="label">${esc(s[0])}</div></div>`).join('')}</div>${mix(d.res_label,d.res)}${mix(d.codec_label,d.codec)}${mix(d.cert_label,d.cert)}`);}
async function showServer(){const s=config.server||{};showModal('Server settings',`<div class="grid2"><div><h3 style="color:var(--primary)">Plex</h3>
 <div class="row"><label>URL</label><input id="plexUrl" type="text" value="${esc(s.plex_url||'')}" placeholder="http://192.168.1.10:32400"></div>
 <div class="row"><label>Token</label><input id="plexToken" type="password" value="${esc(s.plex_token||'')}"></div>
 <div class="row"><label>Section</label><input id="plexSection" type="text" value="${esc(s.plex_section||'')}"></div>
 <button class="btn sm" onclick="testServer('Plex')">Test connection</button></div>
 <div><h3 style="color:var(--primary)">Jellyfin</h3>
 <div class="row"><label>URL</label><input id="jfUrl" type="text" value="${esc(s.jellyfin_url||'')}" placeholder="http://192.168.1.10:8096"></div>
 <div class="row"><label>API key</label><input id="jfToken" type="password" value="${esc(s.jellyfin_token||'')}"></div>
 <button class="btn sm" onclick="testServer('Jellyfin')">Test connection</button></div></div>
 <div style="margin-top:18px;display:flex;gap:8px"><button class="btn primary sm" onclick="saveServer()">Save</button><button class="btn sm ghost" onclick="closeModal()">Close</button></div>`);}
async function testServer(kind){const body=kind==='Plex'?{kind,url:$('plexUrl').value,token:$('plexToken').value}:{kind,url:$('jfUrl').value,token:$('jfToken').value};
 try{const r=await api('/api/server/test',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(body)});toast(r.ok?'Connection OK':('Failed: '+r.message));}catch(e){toast('Failed: '+e.message);}}
async function saveServer(){config.server={plex_url:$('plexUrl').value,plex_token:$('plexToken').value,plex_section:$('plexSection').value,jellyfin_url:$('jfUrl').value,jellyfin_token:$('jfToken').value};await saveConfig();closeModal();toast('Server settings saved');}
async function browse(path){const target=path!==undefined?path:($('folder').value||'');
  const d=await api('/api/browse'+(target?'?path='+encodeURIComponent(target):''));if(d.error){toast(d.error);return;}
  const drives=(d.drives||[]).map(x=>`<button class="chip" data-go="${esc(x.path)}" title="${esc(x.kind)} drive">${esc(x.label)} <span class="muted">${esc(x.kind)}</span></button>`).join('');
  showModal('Choose folder',`<p class="muted">${esc(d.path)}</p>
   <div class="chips" style="margin-bottom:10px">${drives}</div>
   <div style="display:flex;gap:8px;margin-bottom:12px;flex-wrap:wrap">
     <button class="btn sm" id="browseUp">↑ ${d.parent?'Up':'All drives'}</button>
     <button class="btn primary sm" id="browseUse">Use this folder</button>
   </div>
   <div style="display:flex;gap:8px;margin-bottom:12px">
     <input id="uncPath" type="text" placeholder="\\\\server\\share\\folder" aria-label="Network path">
     <button class="btn sm" id="uncGo">Go</button>
   </div>
   ${d.message?`<p class="muted">${esc(d.message)}</p>`:''}
   ${d.entries.map(e=>`<div class="stat" style="margin-bottom:6px;cursor:pointer" data-go="${esc(e.path)}">📁 ${esc(e.name)}</div>`).join('')}`);
  $('browseUp').onclick=()=>browse(d.parent||'\\\\');
  $('browseUse').onclick=()=>pickFolder(d.path);
  $('uncGo').onclick=()=>browse($('uncPath').value.trim());
  $('uncPath').addEventListener('keydown',e=>{if(e.key==='Enter')browse($('uncPath').value.trim());});
  document.querySelectorAll('#modal [data-go]').forEach(el=>el.onclick=()=>browse(el.dataset.go));}
function browsePath(p){$('folder').value=p;browse();}
function pickFolder(p){$('folder').value=p;closeModal();saveConfig();toast('Folder selected');}
async function doScan(){await saveConfig();const r=await api('/api/scan',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(collectConfig())});if(!r.ok){toast(r.message);return;}
 $('scanBtn').textContent='Cancel Scan';$('scanBtn').onclick=stopScan;$('pauseBtn').style.display='inline-block';toast('Scan started');}
async function stopScan(){await api('/api/stop',{method:'POST'});toast('Cancelling…');}
async function togglePause(){const s=(await api('/api/status')).paused;await api('/api/'+(s?'resume':'pause'),{method:'POST'});$('pauseBtn').textContent=s?'Pause':'Resume';}
function applyState(s){const pct=s.total?Math.round(s.current/s.total*100):0;$('progressBar').style.width=pct+'%';
 $('status').textContent=s.scanning?`${s.message} — ${s.current}/${s.total} ${s.filename}`:s.message;
 const err=$('errorBar');if(s.errors?.length){err.style.display='block';err.innerHTML=s.errors.slice(-8).map(e=>`<div>⚠ ${esc(e.time)} ${esc(e.message)}</div>`).join('');}else err.style.display='none';
 if(!s.scanning&&$('scanBtn').textContent==='Cancel Scan'){$('scanBtn').textContent=scanLabel();$('scanBtn').onclick=doScan;$('pauseBtn').style.display='none';loadConfig().then(renderPrices);loadResults();}
 if(s.services){$('serviceFilter').innerHTML='<option>All services</option>'+s.services.map(x=>`<option>${esc(x)}</option>`).join('');}}
function connectEvents(){const es=new EventSource('/api/events');es.onmessage=e=>{try{applyState(JSON.parse(e.data));}catch(_){}};es.onerror=()=>{};}
$('scanBtn').onclick=doScan;$('pauseBtn').onclick=togglePause;
$('themeBtn').onclick=async()=>{const c=document.documentElement.dataset.theme;document.documentElement.dataset.theme=c==='Dark'?'Light':'Dark';$('themeBtn').textContent=c==='Dark'?'☀':'☾';await saveConfig();};
$('settingsBtn').onclick=()=>{const hidden=$('sidebar').classList.toggle('collapsed');$('settingsBtn').setAttribute('aria-expanded',String(!hidden));};$('browseBtn').onclick=()=>browse();$('serverBtn').onclick=showServer;
$('optimizeBtn').onclick=showOptimizer;$('showsBtn').onclick=showShows;$('healthBtn').onclick=showHealth;
$('errorsBtn').onclick=async()=>{const d=await api('/api/errors');showModal('Persistent error log',d.lines.length?`<pre>${esc(d.lines.join(''))}</pre><p class="muted">${esc(d.path)}</p>`:'<p class="muted">No errors recorded.</p>');};
$('imdbBtn').onclick=async()=>{const r=await api('/api/imdb/status');if(r.installed){toast(`Dataset already installed (${r.size_mb.toFixed(0)} MB)`);return;}const s=await api('/api/imdb/download',{method:'POST'});toast(s.message||(s.ok?'Download started; watch the status bar.':'Could not start'));};
$('tableBtn').onclick=()=>setView('table');$('gridBtn').onclick=()=>setView('grid');setView('table');
$('exportBtn').onclick=()=>{location.href='/api/export?fmt='+$('exportFmt').value+'&library='+libraryKind;};
$('clearBtn').onclick=async()=>{await api('/api/clear',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({library:libraryKind})});rows=[];renderTable();renderGrid();toast('Cleared');};
$('confirmBtn').onclick=async()=>{if(!selected.size){toast('Select rows first');return;}const r=await api('/api/results/confirm',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({paths:[...selected]})});toast(`Confirmed ${r.confirmed} row(s)`);loadResults();};
$('search').addEventListener('input',()=>{clearTimeout(window._t);window._t=setTimeout(loadResults,250);});
$('typeFilter').onchange=loadResults;$('serviceFilter').onchange=loadResults;
document.querySelectorAll('#chips .chip').forEach(b=>b.onclick=()=>{const f=b.dataset.f;filters[f]=!filters[f];b.classList.toggle('active',filters[f]);loadResults();});
document.querySelectorAll('th[data-s]').forEach(th=>th.onclick=()=>{const k=th.dataset.s;sortDir=sortKey===k?-sortDir:1;sortKey=k;renderTable();});
['source','folder','apiKey','region','workers','exclude','offline','enrich','tvmaze','anilist','anidb','imdbOffline','omdbKey','thetvdbKey','traktId','osKey','reqPerMin','reviewThreshold','currency','budget','maxServices','spotifyId','spotifySecret','spotifyMarket','youtubeKey','comicvineKey','useSpotify','useYTMusic','useDeezer','useAppleMusic','useMusicBrainz','checkAudible','checkSpotifyAB','checkAppleBooks','checkGoogleBooks','checkKindle','checkKobo','checkKindleComics','checkGooglePlayBooks','checkKoboComics'].forEach(id=>$(id).addEventListener('change',saveConfig));
$('libraryKind').addEventListener('change',async()=>{libraryKind=$('libraryKind').value;await saveConfig();applyLibraryKind(true);});
(async function init(){
 document.querySelectorAll('.row').forEach(row=>{const l=row.querySelector('label'),c=row.querySelector('input,select');if(l&&c&&!c.getAttribute('aria-label'))c.setAttribute('aria-label',l.textContent.trim());});
 await loadConfig();applyLibraryKind(false);connectEvents();const s=await api('/api/status');applyState(s);
 const count=(s.counts&&s.counts[libraryKind])||s.results||0;if(count)loadResults();})();
