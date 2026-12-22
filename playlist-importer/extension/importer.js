// Runs inside music.youtube.com, using the sign-in the page already has.
// playlists.js provides PLAYLIST_IMPORTER_DATA: [[playlist name, [video id, …]], …]
(() => {
  if (window.top !== window) return
  const playlists = window.PLAYLIST_IMPORTER_DATA
  const SET = window.PLAYLIST_IMPORTER_SET || '' // a name here keeps this list's progress apart from other lists
  const BATCH = 50
  const PAUSE = window.PLAYLIST_IMPORTER_PAUSE ?? 1000
  const sleep = ms => new Promise(done => setTimeout(done, ms))
  class Problem extends Error {}

  // ----- YouTube Music -----

  function savedSignIn() {
    const cookies = Object.fromEntries(document.cookie.split('; ').map(c => [c.slice(0, c.indexOf('=')), c.slice(c.indexOf('=') + 1)]))
    return cookies.SAPISID || cookies['__Secure-3PAPISID']
  }

  async function call(path, body) {
    const secret = savedSignIn()
    if (!secret) throw new Problem('Sign in to YouTube Music on this page first, then reload it.')
    const now = Math.floor(Date.now() / 1000)
    const digest = await crypto.subtle.digest('SHA-1', new TextEncoder().encode(`${now} ${secret} ${location.origin}`))
    const hash = [...new Uint8Array(digest)].map(b => b.toString(16).padStart(2, '0')).join('')
    const headers = {
      'Content-Type': 'application/json',
      'Authorization': `SAPISIDHASH ${now}_${hash}`,
      'X-Origin': location.origin,
      'X-Goog-AuthUser': String(ytcfg.get('SESSION_INDEX') ?? 0),
    }
    if (ytcfg.get('DELEGATED_SESSION_ID')) headers['X-Goog-PageId'] = ytcfg.get('DELEGATED_SESSION_ID')
    const reply = await fetch(`/youtubei/v1/${path}?prettyPrint=false`, {
      method: 'POST', credentials: 'include', headers,
      body: JSON.stringify({ context: ytcfg.get('INNERTUBE_CONTEXT'), ...body }),
    })
    return { code: reply.status, data: await reply.json().catch(() => ({})) }
  }

  function explain({ code, data }) {
    if (code === 401 || code === 403) return new Problem('YouTube Music has signed you out. Reload this page, then press the button again.')
    if (code === 429) return new Problem('YouTube is asking for a break. Try again in a few hours. Your progress is saved.')
    return new Problem(`YouTube Music said no (${code}${data.error?.message ? ': ' + data.error.message : ''}). Your progress is saved, so try again later.`)
  }

  async function accountName() {
    const reply = await call('account/account_menu', {})
    if (reply.code !== 200) throw explain(reply)
    const header = reply.data.actions?.[0]?.openPopupAction?.popup?.multiPageMenuRenderer?.header?.activeAccountHeaderRenderer
    if (!header) throw new Problem('Sign in to YouTube Music on this page first, then reload it.')
    return [header.accountName, header.channelHandle].map(x => x?.runs?.[0]?.text).filter(Boolean).join(' ')
  }

  async function createPlaylist(name) {
    // Not retried: if only the reply was lost, a retry would make a second copy
    const reply = await call('playlist/create', { title: name, description: 'Imported from Spotify', privacyStatus: 'PRIVATE' })
    if (reply.code !== 200 || !reply.data.playlistId) throw explain(reply)
    return reply.data.playlistId
  }

  // Returns how many songs YouTube refused
  async function addSongs(playlistId, ids) {
    let reply
    for (const wait of [2000, 8000, 20000, 0]) {
      try {
        reply = await call('browse/edit_playlist', {
          playlistId,
          // "Skip" ignores songs already in the playlist, so repeating a batch is safe
          actions: ids.map(id => ({ action: 'ACTION_ADD_VIDEO', addedVideoId: id, dedupeOption: 'DEDUPE_OPTION_SKIP' })),
        })
      } catch (e) {
        if (e instanceof Problem || !wait) throw e
        reply = null
      }
      if (reply && reply.code !== 429 && reply.code < 500) break
      if (wait) await sleep(Math.min(wait, PAUSE * 20))
    }
    if (reply.code === 200 && String(reply.data.status).includes('SUCCEEDED')) return 0
    if (reply.code !== 200 && reply.code !== 400) throw explain(reply)
    if (ids.length === 1) return 1
    // One bad song can sink a whole batch, so narrow it down
    const half = ids.length >> 1
    const refused = await addSongs(playlistId, ids.slice(0, half)) + await addSongs(playlistId, ids.slice(half))
    if (refused === ids.length && ids.length >= 10) throw new Problem('YouTube Music wouldn’t add any songs to a playlist. Was it deleted?')
    return refused
  }

  // ----- Progress, kept separately for each account -----

  let key, progress
  function loadProgress(account) {
    key = 'playlist-importer:' + (SET && SET + ':') + account
    progress = JSON.parse(localStorage.getItem(key) || '{}') // { playlist number: { id, sent, refused } }
  }
  const save = () => localStorage.setItem(key, JSON.stringify(progress))
  const finished = i => progress[i]?.sent >= playlists[i][1].length
  const remaining = () => playlists.map((_, i) => i).filter(i => !finished(i))

  // ----- Panel (no innerHTML: YouTube blocks it) -----

  const el = (tag, style, text = '') => { const e = document.createElement(tag); e.style.cssText = style; e.textContent = text; return e }
  const host = el('div', 'position:fixed;right:20px;bottom:90px;z-index:2147483647')
  const box = el('div', 'width:340px;box-sizing:border-box;padding:18px;border-radius:12px;background:#fff;color:#1c1b1a;font:16px/1.45 system-ui,sans-serif;box-shadow:0 6px 30px rgba(0,0,0,.5)')
  const heading = el('div', 'font-weight:700;font-size:18px;margin-bottom:6px', 'Your Spotify playlists')
  const text = el('div', 'margin-bottom:12px;overflow-wrap:anywhere', 'Checking your account…')
  text.setAttribute('role', 'status')
  const bar = el('progress', 'width:100%;margin-bottom:12px;display:none')
  const buttonStyle = 'display:none;width:100%;min-height:44px;margin-top:8px;border-radius:8px;font:600 16px system-ui,sans-serif;cursor:pointer;'
  const all = el('button', buttonStyle + 'border:0;background:#b3202a;color:#fff')
  const one = el('button', buttonStyle + 'border:1px solid #aaa;background:#fff;color:#1c1b1a')
  const stop = el('button', buttonStyle + 'border:1px solid #aaa;background:#fff;color:#1c1b1a', 'Pause')
  box.append(heading, text, bar, all, one, stop)
  host.attachShadow({ mode: 'open' }).append(box)
  // Keep key presses away from the player's shortcuts
  for (const type of ['keydown', 'keyup', 'keypress']) host.addEventListener(type, e => e.stopPropagation())
  const show = (e, on) => { e.style.display = on ? 'block' : 'none' }

  let account, running = false, stopping = false
  const count = (n, word) => `${n.toLocaleString()} ${word}${n === 1 ? '' : 's'}`

  function idle(message) {
    const left = remaining()
    const refused = Object.values(progress).reduce((n, p) => n + (p.refused || 0), 0)
    if (!left.length) message = (playlists.length === 1 ? `All done! “${playlists[0][0]}” is in your Library.` : `All done! ${count(playlists.length, 'playlist')} are in your Library.`) + (refused ? ` ${count(refused, 'song')} couldn’t be added.` : '')
    text.textContent = message || `Signed in as ${account}. ${count(left.length, 'playlist')} to add.`
    all.textContent = playlists.length === 1 ? `Add “${playlists[0][0]}”` : left.length === playlists.length ? 'Add all my playlists' : `Add the other ${left.length}`
    const small = left.find(i => playlists[i][1].length >= 5 && playlists[i][1].length <= 15) ?? left[0]
    one.textContent = left.length ? `Try one first: ${playlists[small][0]}` : ''
    one.onclick = () => run([small])
    all.onclick = () => run(remaining())
    show(all, left.length); show(one, playlists.length > 1 && left.length === playlists.length); show(stop, false); show(bar, false)
  }

  async function addPlaylist(i) {
    const [name, ids] = playlists[i]
    if (!progress[i]) {
      progress[i] = { id: await createPlaylist(name), sent: 0, refused: 0 }
      save()
      await sleep(PAUSE)
    }
    const p = progress[i]
    while (p.sent < ids.length && !stopping) {
      const batch = ids.slice(p.sent, p.sent + BATCH)
      p.refused += await addSongs(p.id, batch)
      p.sent += batch.length
      save()
      await sleep(PAUSE)
    }
  }

  async function run(list) {
    if (running) return
    running = true; stopping = false
    show(all, false); show(one, false); show(stop, true); show(bar, true)
    stop.disabled = false; stop.textContent = 'Pause'
    bar.max = list.length
    let message = ''
    try {
      // The lock stops a second tab from adding everything twice
      await navigator.locks.request(key, { ifAvailable: true }, async lock => {
        if (!lock) throw new Problem('Your playlists are already being added in another tab.')
        loadProgress(account)
        for (const [n, i] of list.entries()) {
          if (stopping) break
          if (finished(i)) continue
          bar.value = n
          text.textContent = `Adding ${n + 1} of ${list.length}: ${playlists[i][0]}. Keep this tab open and in view.`
          await addPlaylist(i)
        }
      })
      if (stopping) message = 'Paused.'
      else if (list.length === 1) message = `Added “${playlists[list[0]][0]}”. Look for it in your Library, then add the rest.`
    } catch (e) {
      message = e instanceof Problem ? e.message : 'The connection dropped. Your progress is saved, so press the button to carry on.'
      console.error('Playlist Importer:', e)
    }
    running = false
    idle(message)
  }

  stop.onclick = () => { stopping = true; stop.disabled = true; stop.textContent = 'Pausing…' }
  window.addEventListener('beforeunload', e => { if (running) e.preventDefault() })

  async function start() {
    document.documentElement.append(host)
    try {
      for (let i = 0; i < 40 && !window.ytcfg?.get?.('INNERTUBE_CONTEXT'); i++) await sleep(250)
      if (!window.ytcfg?.get?.('INNERTUBE_CONTEXT')) throw new Problem('YouTube Music didn’t finish loading. Reload this page.')
      account = await accountName()
      loadProgress(account)
      idle()
    } catch (e) {
      text.textContent = e instanceof Problem ? e.message : 'Couldn’t reach YouTube Music. Reload this page.'
    }
  }
  start()
})()
