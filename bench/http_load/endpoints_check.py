"""Every post an endpoint returns must equal GET /reviews/{id} for the same viewer."""
import asyncio, json, os, sys
os.environ["DATABASE_URL"]="postgresql+asyncpg://bench:bench@localhost:5544/musicrant_bench"; os.environ["MIRROR_DATABASE_URL"]=os.environ["DATABASE_URL"]
os.environ["REDIS_URL"]="redis://localhost:6399/0"; os.environ["SECRET_KEY"]="local-loadtest-only-"+"x"*40
sys.path.insert(0,"/Users/mariusss/Coding/MusicRant/MusicRantAPI")
import httpx
from app.core.security import create_access_token
ids=json.load(open("case_ids.json"))
async def main():
    bad=n=0
    async with httpx.AsyncClient(base_url="http://127.0.0.1:8099",timeout=60) as h:
        async def get(uid,path):
            r=await h.get(path,headers={"Authorization":f"Bearer {create_access_token(uid)}"})
            assert r.status_code==200,(path,r.status_code,r.text[:200]); return r.json()
        async def check(uid,name,posts):
            nonlocal bad,n
            for p in posts:
                if p is None: continue
                one=await get(uid,f"/reviews/{p['id']}")
                a=dict(p); a.pop("liked_by",None); one.pop("liked_by",None)
                n+=1
                if a!=one:
                    bad+=1; print("MISMATCH",name,p["id"],{k:(a[k],one[k]) for k in a if a[k]!=one.get(k)})
        for uid in (5000,5001,5005,5008):
            await check(uid,"feed",(await get(uid,"/feed?cursor=0&refresh=true"))["items"])
            await check(uid,"following",(await get(uid,"/feed/following?limit=20"))["items"])
            for author in (5000,5002,5003):
                d=await get(uid,f"/users/{author}/posts?limit=20")
                await check(uid,"profile_posts",[i["post"] for i in d["items"]]+[i["self_reply"] for i in d["items"]])
                await check(uid,"profile_replies",(await get(uid,f"/users/{author}/replies?limit=20"))["items"])
                await check(uid,"pinned",(await get(uid,f"/users/{author}"))["pinned"])
            d=await get(uid,f"/reviews/{ids[0]}/replies?sort=top&cursor=0&limit=20")
            await check(uid,"replies",[i["reply"] for i in d["items"]]+[i["op_reply"] for i in d["items"]])
            await check(uid,"bookmarks",(await get(uid,"/bookmarks?offset=0&limit=20"))["items"])
            await check(uid,"browse-shape",[])
        b=await get(5000,"/browse"); print("browse hot posts:",len(b["hot_posts"]))
        pr=await get(5000,"/projects/"+str((await get(5000,f"/reviews/{ids[10]}")).get("object_id") or 19))
        d=await get(5000,f"/objects/projects/{pr['id']}/reviews?sort=popular&cursor=0"); await check(5000,"object_reviews",d["items"])
    print(f"checked {n} posts across endpoints: {bad} mismatches")
asyncio.run(main())
