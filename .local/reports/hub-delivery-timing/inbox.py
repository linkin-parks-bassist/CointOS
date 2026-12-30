import sys,socketserver,time,json,urllib.parse,pathlib
class Handler(socketserver.StreamRequestHandler):
    def handle(self):
        route=self.rfile.readline().decode().strip()
        after=int(urllib.parse.parse_qs(route.split('?')[1])['after'][0])
        rows=[json.loads(s) for s in pathlib.Path(sys.argv[1]+'.queue').read_text().splitlines()]
        print(time.time(),route,len(rows),flush=True)
        self.wfile.write(json.dumps(dict(cursor=len(rows),messages=rows[after:])).encode()+b'\n')
socketserver.TCPServer.allow_reuse_address=True
socketserver.TCPServer(('127.0.0.1',int(sys.argv[2])),Handler).serve_forever()
