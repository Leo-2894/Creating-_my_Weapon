// gltf-transform이 부르지만 여기서는 쓰지 않는 그림 처리 패키지의 자리. 그림은 model.mjs가 캔버스로 줄인다.
const none = () => { throw new Error('쓰지 않는 기능입니다.'); };
export default none;
export { none as getPixels, none as savePixels, none as lanczos2, none as lanczos3 };
