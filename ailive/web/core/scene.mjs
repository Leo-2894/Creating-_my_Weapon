// 방송 배경(LC-129). 그림을 다 읽은 뒤에 바꿔, 바뀔 때 빈 화면이 보이지 않는다.
// draw(그림의 주소 또는 null, 투명한가). 읽지 못한 그림이면 기본 색을 보인다.
const load = (url) => Object.assign(new Image(), { src: url }).decode();

export function createScene(draw, read = load) {
  let want;
  return async (stage) => {
    if (stage === want) return;
    want = stage;
    const url = stage?.startsWith('/') ? stage : null;
    const ok = url && await read(url).then(() => true, () => false);
    if (stage === want) draw(ok ? url : null, stage === 'clear'); // 읽는 사이에 다른 배경을 골랐으면 그것만 그린다
  };
}
