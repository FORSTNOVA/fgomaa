using System;
using System.IO;
using System.Text;
using System.Threading;
using System.Threading.Tasks;
using System.Windows.Forms;
using Microsoft.Web.WebView2.Core;
using Microsoft.Web.WebView2.WinForms;

namespace FgoDesktop {
    public sealed class Reply {
        public int Status;
        public string Headers;
        public byte[] Body;
    }

    public static class Window {
        const string Host = "fgomaa.invalid";
        const string Origin = "https://" + Host;
        static bool Local(string url) {
            var uri = new Uri(url);
            return uri.Scheme == "https" && uri.Host == Host && uri.IsDefaultPort;
        }

        public static void Run(string assets, string profile, Func<string,string,byte[],Reply> dispatch,
                               Func<bool> busy, Action<string> log) {
            Exception failure = null;
            var thread = new Thread(delegate() {
                try {
                    Application.EnableVisualStyles();
                    Func<string, Form, Form> makeForm = null;
                    makeForm = (startUrl, owner) => {
                        var form = new Form();
                        var view = new WebView2();
                        form.Text = owner == null ? "FGO MAA Assistant" : "FGO MAA · 多账号挂机";
                        form.Width = 1260;
                        form.Height = 820;
                        view.Dock = DockStyle.Fill;
                        form.Controls.Add(view);
                        form.FormClosing += (sender, e) => {
                            if (owner == null && busy()) {
                                e.Cancel = true;
                                MessageBox.Show(form, "请先停止正在运行的任务或采集，再关闭客户端。", form.Text);
                            }
                        };
                        form.Shown += async (sender, args) => {
                            try {
                                var env = await CoreWebView2Environment.CreateAsync(null, profile);
                                await view.EnsureCoreWebView2Async(env);
                                var core = view.CoreWebView2;
                                core.Settings.AreDevToolsEnabled = false;
                                core.Settings.AreDefaultContextMenusEnabled = false;
                                core.Settings.IsWebMessageEnabled = false;
                                core.NavigationStarting += (s,e) => { e.Cancel = !Local(e.Uri); };
                                core.FrameNavigationStarting += (s,e) => { e.Cancel = true; };
                                core.NewWindowRequested += (s,e) => {
                                    e.Handled = true;
                                    if (Local(e.Uri)) makeForm(e.Uri, form).Show(form);
                                };
                                core.WindowCloseRequested += (s,e) => form.Close();
                                core.AddWebResourceRequestedFilter(Origin+"/*",CoreWebView2WebResourceContext.All);
                                core.WebResourceRequested += async (s,e) => {
                                    var defer = e.GetDeferral();
                                    try {
                                        var request = e.Request;
                                        var method = request.Method;
                                        var path = new Uri(request.Uri).PathAndQuery;
                                        if (!path.StartsWith("/api/", StringComparison.Ordinal)) {
                                            var name = new Uri(request.Uri).AbsolutePath.TrimStart('/');
                                            string mime;
                                            switch(name) {
                                                case "index.html": case "accounts.html": mime = "text/html; charset=utf-8"; break;
                                                case "battle.js": case "manual.js": case "interactive.js": case "battlefield.js": mime = "application/javascript; charset=utf-8"; break;
                                                case "battlefield.css": mime = "text/css; charset=utf-8"; break;
                                                default:
                                                    e.Response = env.CreateWebResourceResponse(null, 404, "Not Found", "");
                                                    return;
                                            }
                                            e.Response = env.CreateWebResourceResponse(new MemoryStream(File.ReadAllBytes(Path.Combine(assets,name))),
                                                200, "OK", "Content-Type: "+mime+"\r\nCache-Control: no-store");
                                            return;
                                        }
                                        byte[] body;
                                        using (var bytes = new MemoryStream()) {
                                            if (request.Content != null) request.Content.CopyTo(bytes);
                                            body = bytes.ToArray();
                                        }
                                        var reply = await Task.Run(() => dispatch(method,path,body));
                                        e.Response = env.CreateWebResourceResponse(new MemoryStream(reply.Body), reply.Status,
                                            reply.Status < 400 ? "OK" : "Error", reply.Headers);
                                        if (path == "/api/exit" && reply.Status == 200)
                                            form.BeginInvoke(new Action(form.Close));
                                    } catch(Exception ex) {
                                        log(ex.ToString());
                                        e.Response = env.CreateWebResourceResponse(new MemoryStream(Encoding.UTF8.GetBytes("{\"message\":\"桌面接口异常，请查看客户端日志\"}")),
                                            500, "Error", "Content-Type: application/json; charset=utf-8");
                                    } finally { defer.Complete(); }
                                };
                                core.NavigationCompleted += (s,e) => {
                                    if (!e.IsSuccess) log("Navigation failed: " + e.WebErrorStatus);
                                };
                                core.Navigate(startUrl);
                            } catch(Exception ex) { failure = ex; form.Close(); }
                        };
                        return form;
                    };
                    using (var main = makeForm(Origin + "/index.html", null)) Application.Run(main);
                } catch(Exception ex) { failure = ex; }
            });
            thread.SetApartmentState(ApartmentState.STA);
            thread.Start();
            thread.Join();
            if (failure != null) throw new InvalidOperationException("Desktop window failed", failure);
        }
    }
}
