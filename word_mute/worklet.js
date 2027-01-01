// 마이크 소리를 0.1초(16kHz, 16비트, 한 채널)씩 잘라 넘긴다. 브라우저의 소리 처리 자리에서 따로 도는 파일이다.
class Pieces extends AudioWorkletProcessor {
  piece = new Int16Array(1600);
  filled = 0;

  process([[mic]]) {
    for (const sound of mic ?? []) {
      this.piece[this.filled++] = Math.max(-1, Math.min(1, sound)) * 32767;
      if (this.filled === this.piece.length) {
        this.port.postMessage(this.piece.buffer, [this.piece.buffer]);
        this.piece = new Int16Array(1600);
        this.filled = 0;
      }
    }
    return true;
  }
}

registerProcessor("pieces", Pieces);
