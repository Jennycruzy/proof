"""Warm sandbox: preload the common libraries once, then fork a fresh child per proof script.
Runs as the locked-down user, which can reach only the local key relay."""
import os
os.environ["LITELLM_LOCAL_MODEL_COST_MAP"] = "True"
import os, sys, json, socket, signal, io, time, tempfile, traceback
for m in ["openai","litellm","langchain_fireworks","langchain_openai","langchain_core","pydantic_ai","instructor","dspy","autogen_agentchat","autogen_ext.models.openai","llama_index.llms.fireworks","llama_index.llms.openai_like","requests","httpx","pydantic","anthropic","github","huggingface_hub","llama_index.llms.openai_like"]:
    try: __import__(m)
    except Exception as e: print("skip",m,e,file=sys.stderr)
try:
    import litellm; litellm.completion; litellm.acompletion; litellm.stream_chunk_builder; import litellm.main
    from langchain_fireworks import ChatFireworks; from langchain_openai import ChatOpenAI
    from pydantic_ai import Agent; from pydantic_ai.models.openai import OpenAIChatModel
    import openai; openai.OpenAI; openai.AsyncOpenAI
except Exception as e: print("prewarm",e,file=sys.stderr)
for m in ["litellm.proxy.openai_files_endpoints.common_utils","litellm.litellm_core_utils.prompt_templates.file_id_utils","litellm.llms.base_llm.managed_resources"]:
    try: __import__(m)
    except Exception as e: print("skip",m,e,file=sys.stderr)
import threading
time.sleep(2)
print("threads before serving:",[t.name for t in threading.enumerate()],file=sys.stderr,flush=True)
SOCK=sys.argv[1]
try: os.unlink(SOCK)
except FileNotFoundError: pass
srv=socket.socket(socket.AF_UNIX); srv.bind(SOCK); os.chmod(SOCK,0o666); srv.listen(64)
signal.signal(signal.SIGCHLD, signal.SIG_DFL)
print("ready",flush=True)
while True:
    c,_=srv.accept()
    if os.fork():  # parent: hand off and keep accepting
        c.close(); 
        try: os.waitpid(-1, os.WNOHANG)
        except ChildProcessError: pass
        continue
    srv.close()
    req=json.loads(c.makefile().readline()); d=tempfile.mkdtemp(); out=os.path.join(d,"out")
    t=time.time(); r,w=os.pipe(); pid=os.fork()
    if pid==0:
        fd=os.open(out,os.O_WRONLY|os.O_CREAT); os.dup2(fd,1); os.dup2(fd,2); os.chdir(d)
        os.environ.clear(); os.environ.update({"PATH":"/usr/bin:/bin","HOME":d,"NO_PROXY":"127.0.0.1,localhost","OPENAI_API_KEY":"relay","FIREWORKS_API_KEY":"relay"})
        sys.stdout=io.TextIOWrapper(os.fdopen(1,"wb",0),write_through=True); sys.stderr=sys.stdout
        code=0
        try: exec(compile(req["code"],"proof.py","exec"),{"__name__":"__main__"})
        except SystemExit as e: code=e.code if isinstance(e.code,int) else (0 if e.code is None else 1)
        except BaseException: traceback.print_exc(); code=1
        sys.stdout.flush(); os._exit(code)
    deadline=t+req.get("timeout",25); rc=None
    while time.time()<deadline:
        p,st=os.waitpid(pid,os.WNOHANG)
        if p: rc=os.waitstatus_to_exitcode(st); break
        time.sleep(0.02)
    if rc is None: os.kill(pid,9); os.waitpid(pid,0); rc=-9
    txt=open(out,errors="replace").read()[-3000:] + ("" if rc!=-9 else "\nTIMEOUT")
    c.sendall((json.dumps({"out":txt,"rc":rc,"s":time.time()-t})+"\n").encode()); c.close(); os._exit(0)
