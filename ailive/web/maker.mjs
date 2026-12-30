// 상품 사진을 3D로 바꾸는 칸. 같은 칸이 준비 화면, 등록 창, 방송 중 화면에 놓인다. 만드는 일은 서버가 하고, 줄이는 일은 브라우저가 한다.
const SIDES = { front: '앞', back: '뒤', left: '왼쪽', right: '오른쪽' };
const ask = (to) => `상품 사진을 외부 서비스 fal로 보내 3D를 만듭니다.
사람 얼굴이나 개인정보가 보이는 사진은 넣지 마세요. 상품 이름과 정보는 보내지 않습니다.
fal에 올린 파일은 1시간 뒤 지워집니다.
${to ? `사진 한 장으로 만들면 사진이 ${to}에도 가고, 거기서 언제 지워지는지는 알 수 없습니다.\n` : ''}여러 방향으로 만들면 사진이 Tripo에도 가고, 거기서 언제 지워지는지는 알 수 없습니다.
이 안내는 처음 한 번만 나옵니다. 보낼까요?`;
const mb = (n) => `${(n / 1048576).toFixed(1)}MB`;

export function createMaker({ api, raw, el, act }) {
  let about = null; // 열쇠가 있는지, 오늘 만든 수
  const jobs = new Map(); // 고른 사진들 → 만들기의 모습. 화면을 다시 그려도 이어진다
  const sides = new Map(); // 사진의 주소 → 고른 방향
  const boxes = new Set(); // 지금 화면에 있는 칸

  const sideOf = (p, u) => sides.get(u) ?? (u === p.photos[0] ? 'front' : '');
  function picked(p) { return Object.fromEntries(Object.keys(SIDES).flatMap((s) => { const u = p.photos.find((x) => sideOf(p, x) === s); return u ? [[s, u]] : []; })); }
  const idOf = (photos) => JSON.stringify(photos);
  const sweep = () => { for (const b of boxes) if (!b.el.isConnected) { b.clear(); boxes.delete(b); } };
  const redraw = () => { sweep(); for (const b of boxes) b.draw(); };
  const put = (id, now) => { if (now.about) about = now.about; jobs.set(id, now); redraw(); };

  // 서버가 다 만들 때까지 묻고, 받은 것을 줄여 저장한다. 줄이는 것은 돈이 들지 않는다.
  async function follow(id, now) {
    const began = Date.now() - now.s * 1000;
    let lost = 0;
    while (now.state === 'making') {
      put(id, { ...now, began });
      await new Promise((r) => { setTimeout(r, 1000); });
      try { now = await api('GET', `solids/${now.print}`); lost = 0; } catch (e) { if ((lost += 1) > 30 || e.status) throw e; }
    }
    if (now.state === 'none') throw new Error('서버가 다시 켜져 만들던 것이 사라졌습니다.');
    if (now.id && !now.url) {
      const why = now.why; // 다시 만들기는 실패했지만 전에 만든 것이 있다
      put(id, { ...now, state: 'making', step: '3D를 줄이는 중', began });
      const got = await raw(`solids/${now.id}/file`);
      if (!got.ok) throw new Error('만든 3D를 읽지 못했습니다.');
      const { shrinkModel } = await import('./core/model.mjs');
      const made = await shrinkModel(await got.blob(), (step) => put(id, { ...now, state: 'making', step, began }));
      now = { ...await api('PUT', `solids/${now.id}/file`, made.blob), note: `${mb(made.from.bytes)} → ${mb(made.to.bytes)}${made.why ? `\n${made.why}` : ''}`, ...(why ? { why } : {}) };
    }
    put(id, now);
  }

  async function start(photos, again) {
    const id = idOf(photos);
    const before = jobs.get(id);
    if (before?.state === 'making') return; // 두 번 눌러도 한 번이다
    const agree = about.agreed || confirm(ask(about.to));
    if (!agree) return;
    put(id, { ...before, state: 'making', step: '사진을 읽는 중', began: Date.now() });
    try {
      await follow(id, await api('POST', 'solids', { photos, again, agree }));
    } catch (e) {
      put(id, { ...(before?.url ? before : {}), state: 'failed', why: e.message });
      throw e.status === 403 ? e : null;
    }
  }

  async function save(id, name) {
    const got = await raw(`solids/${id}/file`);
    if (!got.ok) throw new Error('만든 3D를 읽지 못했습니다.');
    const url = URL.createObjectURL(await got.blob());
    el('a', { href: url, download: `${name || '상품'}.glb` }).click();
    setTimeout(() => URL.revokeObjectURL(url), 60000);
  }

  // use(url): 그 상품에 3D를 붙인다. null이면 사진만 쓴다.
  function box(p, use) {
    const root = el('div', { className: 'maker' });
    let [view, shown] = [null, null]; // 돌려 보는 3D. 같은 것이면 다시 만들지 않는다
    const stage = el('div', { className: 'solid' });
    const clear = () => { view?.dispose(); [view, shown] = [null, null]; };
    const me = { el: root, clear, id: () => idOf(picked(p)), draw };
    const button = (text, fn, props = {}) => { const b = el('button', { type: 'button', textContent: text, ...props }); b.onclick = act(async () => { try { await fn(); } catch (e) { if (e) throw e; } }); return b; };

    function turn(url) {
      if (shown === url) return;
      clear();
      shown = url;
      stage.replaceChildren();
      import('./core/turntable.mjs').then((m) => m.createTurntable(stage, url)).then((v) => { if (shown === url && root.isConnected) view = v; else v.dispose(); })
        .catch(() => { if (shown === url) stage.textContent = '이 브라우저에서는 3D를 미리 볼 수 없습니다.'; });
    }

    function draw() {
      if (!p.photos.length) { root.hidden = true; return; }
      root.hidden = false;
      const title = el('b', { textContent: '사진을 3D로 바꾸기' });
      if (!about) { root.replaceChildren(title); return; }
      const [photos, job] = [picked(p), jobs.get(me.id())];
      const count = Object.keys(photos).length;
      const price = `예상 $${(count > 1 ? about.many : about.each).toFixed(2)}`;
      const busy = job?.state === 'making';
      const full = about.used >= about.most;
      const status = el('p', { className: job?.state === 'failed' ? 'wrong' : 'info' });
      status.setAttribute('role', 'status');
      const pick = p.photos.length > 1 && about.key ? [el('p', { className: 'info', textContent: '어느 방향에서 찍은 사진인지 고르세요. 앞은 꼭 있어야 하고, 뒤와 옆이 있으면 더 비슷해집니다.' }), el('div', { className: 'photos' }, ...p.photos.map((u, n) => {
        const list = el('select', { ariaLabel: `사진 ${n + 1}의 방향`, disabled: busy }, el('option', { value: '', textContent: '쓰지 않음' }), ...Object.entries(SIDES).map(([k, v]) => el('option', { value: k, textContent: v })));
        list.value = sideOf(p, u);
        list.onchange = () => { for (const x of p.photos) if (x !== u && list.value && sideOf(p, x) === list.value) sides.set(x, ''); sides.set(u, list.value); redraw(); };
        return el('figure', {}, el('img', { src: u, alt: '' }), list);
      }))] : [];
      const used = el('p', { className: 'info', textContent: `오늘 ${about.used}번 만듦(어림 $${about.usd.toFixed(2)}), 하루 ${about.most}번까지` });
      const bar = el('div', { className: 'bar' });
      if (busy) {
        const tick = () => { status.textContent = `${job.step} · ${Math.max(0, Math.round((Date.now() - job.began) / 1000))}초 지남`; };
        tick();
        const timer = setInterval(() => { if (status.isConnected) tick(); else clearInterval(timer); }, 1000);
        bar.append(el('progress', { ariaLabel: '3D 만드는 중' }));
      } else if (job?.state === 'failed') status.textContent = `3D를 만들지 못했습니다. ${job.why}\n${job.url ? '전에 만든 3D는 그대로 있습니다.' : '사진을 그대로 씁니다.'}`;
      const made = !busy && job?.url;
      if (made) {
        turn(job.url);
        if (job.state === 'made') status.textContent = `AI가 만든 3D입니다. 안 보이는 쪽은 AI가 지어낸 것이라 실제와 다를 수 있습니다.${job.s ? ` 만드는 데 ${job.s}초 걸렸습니다.` : ''}${job.note ? `\n${job.note}` : ''}`;
        const on = p.model === job.url;
        bar.append(button(on ? '쓰는 중' : '쓰기', async () => { await use(job.url); redraw(); }, { className: 'main', disabled: on }), button(`다시 만들기 (${price})`, () => start(photos, true), { disabled: full || !about.key }),
          button('사진만 쓰기', async () => { if (on) await use(null); jobs.delete(me.id()); redraw(); }), button('GLB 저장', () => save(job.id, p.name)));
      } else {
        clear();
        if (!busy && about.key) bar.append(button(`3D로 바꾸기 (${price})`, () => start(photos, false), { disabled: !photos.front }));
      }
      const no = about.key ? [] : [el('p', { className: 'info', textContent: '3D로 바꾸려면 fal의 열쇠가 필요합니다. fal.ai에서 키를 만들어 이 컴퓨터의 환경 변수 FAL_KEY에 넣고 서버를 다시 켜세요. 키를 이 화면이나 채팅에 적지 마세요. 없어도 다른 기능은 그대로 됩니다.' })];
      root.replaceChildren(title, ...no, ...pick, ...(made ? [stage] : []), ...(status.textContent ? [status] : []), bar, ...(about.key ? [used] : []),
        ...(full && about.key ? [el('p', { className: 'wrong', textContent: `오늘의 한도 ${about.most}번에 닿았습니다. 전에 만든 사진은 그대로 쓸 수 있고, 새로 만들기는 내일 됩니다.` })] : []), ...(count > 1 ? [el('p', { className: 'info', textContent: `${count}방향으로 만듭니다. 사진이 Tripo에도 갑니다.` })] : []));
    }
    boxes.add(me);
    draw();
    queueMicrotask(sweep); // 새로 그려 사라진 칸의 3D를 치운다
    return root;
  }
  return { box, load: async () => { about = await api('GET', 'solids'); redraw(); } };
}
