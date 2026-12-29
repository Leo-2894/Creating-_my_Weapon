// 캐릭터 그림을 움직이는 자리 하나. pose()가 준 값만 그린다.
export function createCharacter(box) {
  box.innerHTML = '<div class="body"><img alt=""><i class="mouth" hidden></i></div>';
  const [body] = box.children;
  const [img, lips] = body.children;
  let spot = null;
  return {
    set(character) {
      if (character?.image && !img.src.endsWith(character.image)) img.src = character.image;
      img.alt = 'AI 진행자 캐릭터';
      spot = character?.mouth ?? null;
      lips.hidden = !spot;
    },
    draw({ tilt, x, y, squash, mouth }) {
      body.style.transform = `translate(${100 * x}%, ${100 * y}%) rotate(${tilt}deg) scale(${1 + squash / 2}, ${1 - squash})`;
      if (!spot) return;
      const w = spot.size * 100;
      lips.style.cssText = `left:${spot.x * 100}%;top:${spot.y * 100}%;width:${w * (1 - 0.25 * mouth)}%;aspect-ratio:${1 / (0.08 + 0.75 * mouth)};opacity:${mouth > 0.08 ? 1 : 0}`;
    },
  };
}
