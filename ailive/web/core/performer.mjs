// 진행자의 자리. 2D와 3D 가운데 고른 것을 보이고, 3D가 안 되거나 느리면 2D로 바꾼다.
import { createCharacter } from './character.mjs';
import { pose } from './stage.mjs';

export function createPerformer(box, { onKind = () => {} } = {}) {
  const [flatBox, solidBox] = [document.createElement('div'), document.createElement('div')];
  flatBox.className = 'flat';
  solidBox.className = 'solidbox';
  solidBox.hidden = true;
  box.replaceChildren(flatBox, solidBox);
  const flat = createCharacter(flatBox);
  const broken = new Set(); // 이 화면에서 안 되는 3D의 주소
  let loading = Promise.resolve();
  let style; // 움직임의 성격. 없으면 보통이다
  let solid = null; // { url, face, view }

  function use3d(on, why = '') {
    solidBox.hidden = !on;
    flatBox.hidden = on;
    onKind(on ? '3d' : '2d', why);
  }
  function drop(why) {
    solid?.view?.dispose();
    solid = null;
    use3d(false, why);
  }
  return {
    get kind() { return solidBox.hidden ? '2d' : '3d'; },
    get body() { return solid?.view ?? null; },
    get flat() { return flat; },
    ready: () => loading, // 3D를 다 읽거나 포기할 때까지
    set(c) { style = c?.style ?? undefined; loading = change(c); return loading; },
    draw(say, now) {
      if (solid?.view && !solidBox.hidden) solid.view.draw(pose(say, now, undefined, style), now);
      else flat.draw(pose(say, now, flat.has, style), now);
    },
  };
  async function change(c) {
    flat.set(c); // 3D일 때도 2D를 준비해 둔다
    const url = c?.kind === '3d' && c.body?.url;
    if (!url || broken.has(url)) { if (solid || !url) drop(''); return; }
    if (solid?.url === url) {
      const face = JSON.stringify(c.body.face);
      if (solid.view && solid.face !== face) { solid.view.setFace(c.body.face); solid.face = face; }
      return;
    }
    drop('');
    const mine = (solid = { url, face: JSON.stringify(c.body.face), view: null });
    const fail = (why) => { broken.add(url); if (solid === mine) drop(why); };
    try {
      const { createBody } = await import('./body.mjs');
      if (solid !== mine) return;
      const view = await createBody(solidBox, url, c.body.face, { onSlow: () => fail('3D가 느려 2D로 바꿨습니다.') });
      if (solid !== mine) { view.dispose(); return; }
      mine.view = view;
      use3d(true, view.why ? `${view.why} 몸 전체를 움직이는 간단한 모션으로 방송합니다.` : view.arms ? '' : '팔이 접힌 모양이거나 손 뼈가 없어, 상품을 팔 대신 몸과 고개로 가리킵니다.');
      view.resize();
    } catch (e) { fail(`3D를 읽지 못해 2D로 보입니다. ${e.message}`); }
  }
}
