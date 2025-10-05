import os
import re
import socket
from datetime import datetime

class SocketServer:
    def __init__(self):
        self.bufsize = 1024  # recv 버퍼 크기
        # 응답 파일(response.bin) 선택적 사용
        self.RESPONSE = None
        if os.path.exists('./response.bin'):
            with open('./response.bin', 'rb') as f:
                self.RESPONSE = f.read()

        self.REQ_DIR = './request'
        self.IMG_DIR = './images'
        self.createDir(self.REQ_DIR)
        self.createDir(self.IMG_DIR)

    def createDir(self, path):
        """디렉토리 생성"""
        try:
            if not os.path.exists(path):
                os.makedirs(path)
        except OSError:
            print("Error: Failed to create the directory:", path)

    # ---------- 유틸 ----------
    def _now_ts(self):
        # "년-월-일-시-분-초"
        return datetime.now().strftime('%Y-%m-%d-%H-%M-%S')

    def _save_request_raw(self, raw: bytes) -> str:
        """요청 원문(raw bytes)을 request/타임스탬프.bin 으로 저장"""
        out = os.path.join(self.REQ_DIR, f"{self._now_ts()}.bin")
        with open(out, 'wb') as f:
            f.write(raw)
        return out

    def _safe_join(self, *parts):
        return os.path.join(*parts).replace('\\', '/')

    def _send_ok(self, clnt_sock, body_bytes: bytes, content_type=b'text/plain; charset=utf-8'):
        """response.bin이 없을 때 쓰는 간단한 200 OK 응답"""
        headers = [
            b'HTTP/1.1 200 OK',
            b'Server: socketserver v0.1',
            b'Connection: close',
            b'Content-Type: ' + content_type,
            b'Content-Length: ' + str(len(body_bytes)).encode('ascii'),
            b'',
            b'',
        ]
        clnt_sock.sendall(b'\r\n'.join(headers) + body_bytes)

    # ---------- HTTP 요청 수신 ----------
    def _recv_http_request(self, clnt_sock, timeout=5.0) -> bytes:
        """
        소켓에서 HTTP 요청 전체(raw)를 읽어 원문 바이트로 반환.
        헤더를 먼저 받고, Content-Length 기반으로 바디를 끝까지 수신.
        """
        clnt_sock.settimeout(timeout)
        chunks = []
        data = b''
        header_end = -1

        # 헤더까지 우선 수신
        while True:
            chunk = clnt_sock.recv(self.bufsize)
            if not chunk:
                break
            data += chunk
            header_end = data.find(b'\r\n\r\n')
            if header_end != -1:
                break

        if header_end == -1:
            # 헤더를 못 받음(비정상 연결)
            return data

        # 헤더/바디 구분
        headers_bytes = data[:header_end+4]
        body_bytes = data[header_end+4:]

        # Content-Length 추출
        # 헤더는 CRLF 기준 라인 분리
        headers_text = headers_bytes.decode('iso-8859-1', errors='replace')
        content_length = 0
        for line in headers_text.split('\r\n'):
            if line.lower().startswith('content-length:'):
                try:
                    content_length = int(line.split(':', 1)[1].strip())
                except:
                    content_length = 0
                break

        # body가 덜 왔으면 추가 수신
        to_read = max(0, content_length - len(body_bytes))
        while to_read > 0:
            chunk = clnt_sock.recv(min(self.bufsize, to_read))
            if not chunk:
                break
            body_bytes += chunk
            to_read -= len(chunk)

        return headers_bytes + body_bytes

    # ---------- 멀티파트 파싱 ----------
    def _parse_multipart_and_save_images(self, raw: bytes):
        """
        간단한 멀티파트 파서. header에서 boundary를 찾아 body를 boundary 기준으로 split.
        각 part의 헤더에서 filename과 Content-Type을 확인해 image/* 이면 저장.
        """
        # 1) 헤더/바디 분리
        sep = b'\r\n\r\n'
        p = raw.find(sep)
        if p == -1:
            return []

        header = raw[:p].decode('iso-8859-1', errors='replace')
        body = raw[p+4:]

        # 2) boundary 찾기
        ctype = ''
        for line in header.split('\r\n'):
            if line.lower().startswith('content-type:'):
                ctype = line.split(':', 1)[1].strip()
                break
        m = re.search(r'boundary=(.+)', ctype)
        if not m:
            return []

        boundary = m.group(1)
        # boundary가 따옴표로 둘러싸인 경우 제거
        if boundary.startswith('"') and boundary.endswith('"'):
            boundary = boundary[1:-1]
        boundary_bytes = b'--' + boundary.encode('iso-8859-1', errors='replace')

        # 3) 파트 분리
        parts = body.split(boundary_bytes)
        saved = []

        for part in parts:
            # 각 part는 b'\r\n'로 시작할 수 있음 / 종료부는 '--\r\n'
            if not part or part in (b'--\r\n', b'--'):
                continue

            # part 헤더/내용 분리
            # 맨 앞의 \r\n 제거
            if part.startswith(b'\r\n'):
                part = part[2:]

            pp = part.find(sep)
            if pp == -1:
                continue
            pheader = part[:pp].decode('iso-8859-1', errors='replace')
            pbody = part[pp+4:]
            # 끝부분에 들어올 수 있는 \r\n 제거
            if pbody.endswith(b'\r\n'):
                pbody = pbody[:-2]

            # filename, content-type 파악
            disp = ''
            pctype = ''
            for pl in pheader.split('\r\n'):
                ll = pl.lower()
                if ll.startswith('content-disposition:'):
                    disp = pl
                elif ll.startswith('content-type:'):
                    pctype = pl.split(':', 1)[1].strip()

            # Content-Disposition에서 filename 추출
            # 예: Content-Disposition: form-data; name="image"; filename="sample.jpg"
            filename = None
            mfn = re.search(r'filename="([^"]+)"', disp)
            if not mfn:
                mfn = re.search(r'filename=([^;]+)', disp)
            if mfn:
                filename = mfn.group(1).strip().strip('"')

            if filename and pctype.lower().startswith('image/'):
                # 이미지 저장
                safe_name = os.path.basename(filename)
                out_name = f"{self._now_ts()}_{safe_name}"
                out_path = self._safe_join(self.IMG_DIR, out_name)
                with open(out_path, 'wb') as f:
                    f.write(pbody)
                saved.append(out_path)

        return saved

    # ---------- 서버 루프 ----------
    def run(self, ip, port):
        """서버 실행"""
        self.sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self.sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self.sock.bind((ip, port))
        self.sock.listen(10)

        print("Start the socket server...")
        print("\"Ctrl+C\" for stopping the server!\r\n")

        try:
            while True:
                clnt_sock, req_addr = self.sock.accept()
                try:
                    print(f"[+] Connected from {req_addr}, receiving request...")
                    raw = self._recv_http_request(clnt_sock, timeout=5.0)

                    # (실습 1) 요청 원문 저장
                    saved_bin = self._save_request_raw(raw)
                    print(f"    - saved raw request: {saved_bin}")

                    # (실습 2) multipart 이미지 추출 저장
                    saved_imgs = self._parse_multipart_and_save_images(raw)
                    if saved_imgs:
                        print(f"    - saved images: {saved_imgs}")

                    # 응답 전송
                    if self.RESPONSE:
                        clnt_sock.sendall(self.RESPONSE)
                    else:
                        # 기본 OK(JSON 비슷한 텍스트)
                        body = (
                            "OK\n"
                            f"raw_saved: {saved_bin}\n"
                            f"images_saved: {len(saved_imgs)}\n"
                        ).encode('utf-8')
                        self._send_ok(clnt_sock, body, b'text/plain; charset=utf-8')

                except socket.timeout:
                    print("    ! timeout while reading request")
                except Exception as e:
                    print("    ! error:", e)
                finally:
                    clnt_sock.close()

        except KeyboardInterrupt:
            print("\r\nStop the server...")
        finally:
            self.sock.close()


if __name__ == "__main__":
    server = SocketServer()
    server.run("127.0.0.1", 8000)
