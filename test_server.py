import json, os, threading, unittest, urllib.request, urllib.error
from unittest.mock import patch
import server

class ValidationTests(unittest.TestCase):
    def sample(self):
        return {"lines":[{"speaker":"Emma","voice":"en-GB-SoniaNeural","text":"Tea & coffee < please."},{"speaker":"James","voice":"en-US-GuyNeural","text":"Of course!"}],"speed":1.1,"pause":400}
    def test_ssml(self):
        rows,speed,pause,n=server.validate(self.sample())
        out=server.ssml(rows,speed,pause).decode()
        self.assertIn("Tea &amp; coffee &lt; please.",out)
        self.assertIn('rate="+10%"',out)
        self.assertEqual(out.count("<voice name="),2)
        self.assertEqual(out.count('<break time="400ms"/>'),1)
    def test_validation(self):
        for mutation in ({"speed":True},{"pause":-1},{"lines":[]},{"lines":[{"speaker":"a","voice":"unlisted","text":"x"}]},{"lines":[{"speaker":"a","voice":"en-US-GuyNeural","text":"x"*2001}]}):
            with self.subTest(mutation=mutation),self.assertRaises(ValueError):
                server.validate(self.sample()|mutation)
    def test_http(self):
        env={"ENABLE_AZURE_F0":"yes","AZURE_SPEECH_KEY":"dummy","AZURE_SPEECH_REGION":"eastus","ALLOWED_ORIGINS":"https://example.pages.dev"}
        with patch.dict(os.environ,env),patch.object(server,"synthesize",return_value=b"ID3mock"):
            http=server.ThreadingHTTPServer(("127.0.0.1",0),server.API)
            t=threading.Thread(target=http.serve_forever,daemon=True);t.start()
            url=f"http://127.0.0.1:{http.server_port}"
            try:
                self.assertTrue(json.load(urllib.request.urlopen(url+"/health"))["cloud_enabled"])
                req=urllib.request.Request(url+"/api/generate",data=json.dumps(self.sample()).encode(),headers={"Origin":"https://example.pages.dev","Content-Type":"application/json"})
                with urllib.request.urlopen(req) as r:
                    self.assertEqual(r.headers["Content-Type"],"audio/mpeg");self.assertEqual(r.read(),b"ID3mock")
                req=urllib.request.Request(url+"/api/generate",data=b"{}",headers={"Origin":"https://other.pages.dev","Content-Type":"application/json"})
                with self.assertRaises(urllib.error.HTTPError) as err: urllib.request.urlopen(req)
                self.assertEqual(err.exception.code,403)
            finally:http.shutdown();http.server_close();t.join()

if __name__=="__main__":unittest.main()
