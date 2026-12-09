using System;
using System.Collections;
using System.Collections.Generic;
using System.Globalization;
using System.IO;
using System.Net;
using System.Text;
using System.Threading;
using System.Web.Script.Serialization;

internal sealed class ReleaseAssets
{
    internal string Tag;
    internal Dictionary<string,long> Ids = new Dictionary<string,long>(StringComparer.Ordinal);
}

internal static class GitHubAssets
{
    static bool authenticated;
    static readonly Uri Api = new Uri(UpdateTrust.ApiUrl+"/");
    static readonly string Route = "repos/"+UpdateTrust.Repo+"/releases/";
    static bool Test { get { return Api.IsLoopback && Api.Scheme=="http"; } }

    static bool ValidRedirect(Uri uri)
    {
        if(!string.IsNullOrEmpty(uri.UserInfo)) return false;
        if(Test) return uri.IsLoopback && uri.Scheme=="http" && uri.Authority==Api.Authority;
        return uri.Scheme=="https" && uri.IsDefaultPort &&
               (uri.Host=="github.com" || uri.Host.EndsWith(".githubusercontent.com",StringComparison.OrdinalIgnoreCase));
    }

    static HttpWebResponse Open(HttpWebRequest req, CancellationToken stop)
    {
        try { return (HttpWebResponse)req.GetResponse(); }
        catch(WebException ex) {
            var response=ex.Response as HttpWebResponse;
            if(response!=null) return response;
            stop.ThrowIfCancellationRequested();
            throw new IOException("GitHub connection failed ("+ex.Status+").");
        }
    }

    static void Request(string action, bool asset, Stream destination,long limit,bool exact,
                        Action<long> progress,CancellationToken stop)
    {
        var original=new Uri(Api,Route+action);
        var uri=original;
        bool allowCredentials=true;
        string token=authenticated ? GitHubCredentials.ForReleaseApi(original, UpdateTrust.Repo, Test) : null;
        for(int hop=0;hop<=7;hop++) {
            stop.ThrowIfCancellationRequested();
            var req=(HttpWebRequest)WebRequest.Create(uri);
            req.UserAgent="Melee-Stage-Builder-Windows/1";
            req.Accept=asset ? "application/octet-stream" : "application/vnd.github+json";
            req.AllowAutoRedirect=false;
            req.Timeout=asset ? 20000 : 6000; req.ReadWriteTimeout=req.Timeout;
            req.CachePolicy=new System.Net.Cache.RequestCachePolicy(System.Net.Cache.RequestCacheLevel.BypassCache);
            if(allowCredentials){
                req.Headers["X-GitHub-Api-Version"]="2022-11-28";
                if(!string.IsNullOrEmpty(token))req.Headers["Authorization"]="Bearer "+token;
            }
            using(stop.Register(req.Abort))
            using(var response=Open(req,stop)){
                int code=(int)response.StatusCode;
                if((code==401 || code==403 || code==404) && allowCredentials && string.IsNullOrEmpty(token)){
                    token=GitHubCredentials.ForReleaseApi(original,UpdateTrust.Repo,Test);
                    if(!string.IsNullOrEmpty(token)){authenticated=true;continue;}
                }
                if(code>=300 && code<400 && response.Headers["Location"]!=null){
                    Uri next;
                    if(!Uri.TryCreate(uri,response.Headers["Location"],out next) || !ValidRedirect(next))
                        throw new InvalidDataException("Unexpected GitHub asset redirect.");
                    allowCredentials=false;
                    token=null;
                    uri=next;
                    continue;
                }
                if(code!=200)throw new IOException("GitHub release request returned HTTP "+code+".");
                if(response.ContentLength>limit || (exact && response.ContentLength>=0 && response.ContentLength!=limit))
                    throw new InvalidDataException("Unexpected GitHub download size.");
                using(var s=response.GetResponseStream()){
                    byte[] b=new byte[65536];int n;long total=0;
                    while((n=s.Read(b,0,b.Length))>0){
                        stop.ThrowIfCancellationRequested();
                        total+=n;
                        if(total>limit)throw new InvalidDataException("GitHub download exceeded its size limit.");
                        destination.Write(b,0,n);
                        if(progress!=null)progress(total);
                    }
                    if(exact && total!=limit)throw new EndOfStreamException("Incomplete GitHub download.");
                }
                return;
            }
        }
        throw new InvalidDataException("Too many redirects from GitHub.");
    }

    internal static ReleaseAssets Release(string action,CancellationToken stop)
    {
        using(var stream=new MemoryStream()){
            Request(action,false,stream,1024*1024,false,null,stop);
            var parser=new JavaScriptSerializer{MaxJsonLength=1024*1024,RecursionLimit=32};
            var d=parser.Deserialize<Dictionary<string,object>>(Encoding.UTF8.GetString(stream.ToArray()));
            if(d==null || !object.Equals(d["draft"],false) || !object.Equals(d["prerelease"],false))
                throw new InvalidDataException("Expected a published Windows release.");
            var result=new ReleaseAssets {Tag=d["tag_name"] as string};
            var assets=d["assets"] as IEnumerable;
            if(assets==null)throw new InvalidDataException("Missing GitHub release assets.");
            foreach(var value in assets){
                var row=value as Dictionary<string,object>;
                if(row==null)throw new InvalidDataException("Invalid GitHub release asset.");
                var name=row["name"] as string;
                if(name!=UpdateRelease.Manifest && name!=UpdateRelease.Signature && name!=UpdateRelease.Installer) continue;
                var id=row["id"]; long number;
                if((!(id is int) && !(id is long)) || (number=Convert.ToInt64(id,CultureInfo.InvariantCulture))<=0 ||
                    result.Ids.ContainsKey(name))
                    throw new InvalidDataException("Invalid or duplicate GitHub release asset.");
                result.Ids.Add(name,number);
            }
            if(result.Ids.Count!=3)throw new InvalidDataException("No signed Windows update in this GitHub release.");
            return result;
        }
    }

    internal static void Asset(long id,Stream dest,long limit,bool exact,Action<long> progress,CancellationToken stop)
    {
        Request("assets/"+id.ToString(CultureInfo.InvariantCulture),true,dest,limit,exact,progress,stop);
    }
}
