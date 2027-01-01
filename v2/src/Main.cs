using System;
using System.Diagnostics;
using System.IO;
using System.Text;
using System.Text.RegularExpressions;
using System.Threading.Tasks;
using System.Windows;
using System.Windows.Controls;
using System.Windows.Media;
using System.Windows.Media.Imaging;
using System.Windows.Markup;
using System.Windows.Shapes;
using System.Web.Script.Serialization;
using Map=System.Collections.Generic.Dictionary<string,object>;
using IOPath=System.IO.Path;
using ShapePath=System.Windows.Shapes.Path;

[assembly: System.Reflection.AssemblyVersion("3.0.0.11")]
internal sealed class ArkLocal {
    static readonly string Folder=AppDomain.CurrentDomain.BaseDirectory;
    static readonly string Work=IOPath.Combine(Folder,"v2");
    static readonly string Local=Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData);
    static readonly string Data=IOPath.Combine(Local,"ArkPatch","UniversalPreview");
    static readonly string Python=FindPython();
    static string FindPython(){
        string runtime=IOPath.Combine(Folder,"runtime");
        if(Directory.Exists(runtime))return IOPath.Combine(runtime,"python.exe");
        string userPath=IOPath.Combine(Local,@"Programs\Python\Python313\python.exe");
        if(File.Exists(userPath))return userPath;
        return IOPath.Combine(Environment.GetFolderPath(Environment.SpecialFolder.ProgramFiles),@"Python313\python.exe");
    }
    static readonly string LogDir=IOPath.Combine(Data,"logs");
    static readonly string TestDir=IOPath.Combine(Work,"src");
    static JavaScriptSerializer json=new JavaScriptSerializer();
    readonly Grid page;
    readonly Window win;
    bool rollingBack, canRepair, canCleanCache, canChangeStorage, busy, allowPause, stopping, polling;
    string request, mode="", job="", phase="", approval="", cacheBuild="", storageTarget="";
    Map record;
    readonly System.Windows.Threading.DispatcherTimer refresh=new System.Windows.Threading.DispatcherTimer{Interval=TimeSpan.FromSeconds(15)};
    string diagnostic="ArkPatch v3.0.0-preview.11\r\nmode=initializing";
    static string DiagnosticText(Map v){
        var lines=new StringBuilder("ArkPatch v3.0.0-preview.11\r\n");
        foreach(string key in new[]{"appid","mode","rollback","cacheKind","cacheCount","cacheError","steam","build","target","latest","flags","result","touched","download","downloaded","stageBytes","staged","stagingSize","stagingState","depotState","installedCount","differentCount","unknownCount","beta","branch","pathIssue","pathRole","manifestIssue","depot","failureCode","failureOffset"}){
            string value=S(v,key);
            if(Regex.IsMatch(value,@"\A[a-zA-Z0-9_-]{1,24}\z"))lines.AppendLine(key+"="+value);
        }
        string file=S(v,"failureFile");
        if(Regex.IsMatch(file,@"\A[\p{L}\p{N}_-][\p{L}\p{N}_. -]{0,126}\z") && !file.Contains(".."))
            lines.AppendLine("failureFile="+file);
        return lines.ToString();
    }
    void ExportDiagnostic(){
        var dialog=new Microsoft.Win32.SaveFileDialog{Title="保存脱敏诊断报告",Filter="文本文件 (*.txt)|*.txt",DefaultExt=".txt",FileName="ArkPatch-诊断-"+DateTime.Now.ToString("yyyyMMdd-HHmmss")+".txt"};
        string snapshot=diagnostic;
        if(dialog.ShowDialog(win)!=true)return;
        try{File.WriteAllText(dialog.FileName,snapshot,Encoding.UTF8);Label("Note","已保存脱敏诊断报告，仅保存在本机");}
        catch(Exception ex){Info("无法保存诊断报告",ex.Message);}
    }
    static bool AutoCheck(string state){
        return state=="same" || state=="unknown" || state=="pending" || state=="mismatch" || state=="manifest" || state=="recovery";
    }
    DateTime nextScan=DateTime.MinValue;
    int pendingCount;
    string backupPath="",cachePath="",storagePath="",appId="",gameTitle="";
    ComboBox Games {get{return UI<ComboBox>("Games");}}
    void SelectGame(){
        var item=Games.SelectedItem as ComboBoxItem;
        appId=item==null?"":(string)item.Tag;
        gameTitle=item==null?"":(string)item.DataContext;
        approval=job=mode=cacheBuild=backupPath=cachePath="";record=null;
        canCleanCache=canChangeStorage=false;
        diagnostic="ArkPatch v3.0.0-preview.11\r\nmode=initializing";
        Label("Sub",item==null?"STEAM   /   游戏库":gameTitle+"    ·    App ID  "+appId);
        foreach(var key in new[]{"Installed","Target","Latest","Before","After","Network","Blocks","Files","Date"})Label(key,"—");
        Label("Badge","暂无记录"); Label("Save","尚未读取此游戏的更新记录");
        foreach(string key in new[]{"game","cache","backup"}){
            Label("Drive"+key,"—");Label("Free"+key,"—");UI<Border>("Bar"+key).Width=0;
        }
        Btn("Report").IsEnabled=Btn("Cache").IsEnabled=false;
    }
    void Catalog(Map v,bool background=false){
        var previous=appId;
        appId="";Games.Items.Clear();
        var games=Child(v,"games");
        var states=Child(v,"states");
        pendingCount=0;
        nextScan=DateTime.UtcNow.AddMinutes(1);
        if(games!=null)foreach(var row in games){
            if(!Regex.IsMatch(row.Key,@"\A[1-9][0-9]{0,9}\z"))continue;
            string state=S(states,row.Key);
            string tag=state=="large"?"暂存量大":state=="pending"?"待更新":state=="same"?"同版本任务":state=="active"?"已开始":state=="branch"?"检查分支":state=="path"?"检查目录":"";
            if(state=="large" || state=="pending")pendingCount++;
            var item=new ComboBoxItem{Tag=row.Key,DataContext=row.Value,Content=(tag==""?"":tag+"  ·  ")+row.Value,ToolTip=row.Value+" · "+row.Key+(state=="large"?"   Steam 暂存量超过游戏盘可用空间，实际需求以更新方案为准。":"")};
            TextSearch.SetText(item,Convert.ToString(row.Value));
            Games.Items.Add(item);
            if(row.Key==(games.ContainsKey(previous) && S(v,"pending")==""?previous:S(v,"selected")))Games.SelectedItem=item;
        }
        if(Games.SelectedIndex<0 && Games.Items.Count>0)Games.SelectedIndex=0;
        if(background && Games.SelectedItem!=null && (string)((ComboBoxItem)Games.SelectedItem).Tag==previous){
            appId=previous;
            gameTitle=(string)((ComboBoxItem)Games.SelectedItem).DataContext;
            Label("Sub",gameTitle+"    ·    App ID  "+appId);
        }else SelectGame();
        if(appId=="")throw new InvalidOperationException("未找到独立安装的游戏，请检查 Steam 库后刷新。");
    }
    void OpenBackups(){
        if(Directory.Exists(backupPath)) Open(backupPath);
        else Info("恢复目录","首次备份时会自动创建目录。\n"+backupPath);
    }
    [System.Runtime.InteropServices.ComImport, System.Runtime.InteropServices.Guid("DC1C5A9C-E88A-4dde-A5A1-60F82A20AEF7")]
    class FileOpenDialogRCW {}
    [System.Runtime.InteropServices.ComImport, System.Runtime.InteropServices.Guid("43826D1E-E718-42EE-BC55-A1E261C37BFE"), System.Runtime.InteropServices.InterfaceType(System.Runtime.InteropServices.ComInterfaceType.InterfaceIsIUnknown)]
    interface IShellItem {
        void BindToHandler(IntPtr pbc, ref Guid bhid, ref Guid riid, out IntPtr ppv);
        void GetParent(out IShellItem ppsi);
        void GetDisplayName(uint sigdnName, [System.Runtime.InteropServices.MarshalAs(System.Runtime.InteropServices.UnmanagedType.LPWStr)] out string ppszName);
        void GetAttributes(uint sfgaoMask, out uint psfgaoAttribs);
        void Compare(IShellItem psi, uint hint, out int piOrder);
    }
    [System.Runtime.InteropServices.ComImport, System.Runtime.InteropServices.Guid("42f85136-db7e-439c-85f1-e4075d135fc8"), System.Runtime.InteropServices.InterfaceType(System.Runtime.InteropServices.ComInterfaceType.InterfaceIsIUnknown)]
    interface IFileOpenDialog {
        [System.Runtime.InteropServices.PreserveSig] int Show(IntPtr hwndOwner);
        void SetFileTypes(uint cFileTypes, IntPtr rgFilterSpec);
        void SetFileTypeIndex(uint iFileType);
        void GetFileTypeIndex(out uint piFileType);
        void Advise(IntPtr pfde, out uint pdwCookie);
        void Unadvise(uint dwCookie);
        void SetOptions(uint fos);
        void GetOptions(out uint pfos);
        void SetDefaultFolder(IShellItem psi);
        void SetFolder(IShellItem psi);
        void GetFolder(out IShellItem ppsi);
        void GetCurrentSelection(out IShellItem ppsi);
        void SetFileName([System.Runtime.InteropServices.MarshalAs(System.Runtime.InteropServices.UnmanagedType.LPWStr)] string pszName);
        void GetFileName([System.Runtime.InteropServices.MarshalAs(System.Runtime.InteropServices.UnmanagedType.LPWStr)] out string pszName);
        void SetTitle([System.Runtime.InteropServices.MarshalAs(System.Runtime.InteropServices.UnmanagedType.LPWStr)] string pszTitle);
        void SetOkButtonLabel([System.Runtime.InteropServices.MarshalAs(System.Runtime.InteropServices.UnmanagedType.LPWStr)] string pszText);
        void SetFileNameLabel([System.Runtime.InteropServices.MarshalAs(System.Runtime.InteropServices.UnmanagedType.LPWStr)] string pszLabel);
        void GetResult(out IShellItem ppsi);
        void AddPlace(IShellItem psi, int fdap);
        void SetDefaultExtension([System.Runtime.InteropServices.MarshalAs(System.Runtime.InteropServices.UnmanagedType.LPWStr)] string pszDefaultExtension);
        void Close(int hr);
        void SetClientGuid(ref Guid guid);
        void ClearClientData();
        void SetFilter(IntPtr pFilter);
        void GetResults(out IntPtr ppenum);
        void GetSelectedItems(out IntPtr ppsai);
    }
    [System.Runtime.InteropServices.DllImport("shell32.dll", CharSet=System.Runtime.InteropServices.CharSet.Unicode, PreserveSig=true)]
    static extern int SHCreateItemFromParsingName(string pszPath, IntPtr pbc, ref Guid riid, out IShellItem ppv);
    string PickFolder(string initialPath){
        IFileOpenDialog dialog=null;
        IShellItem initItem=null, resultItem=null;
        try{
            dialog=(IFileOpenDialog)new FileOpenDialogRCW();
            uint opts;
            dialog.GetOptions(out opts);
            dialog.SetOptions(opts | 0x20u | 0x40u | 0x8u);
            dialog.SetTitle("选择 ArkPatch 缓存与恢复数据存放目录（建议选大空间磁盘）");
            string seed=initialPath;
            while(!string.IsNullOrEmpty(seed) && !Directory.Exists(seed)){
                string parent=IOPath.GetDirectoryName(seed);
                if(parent==seed)break;
                seed=parent;
            }
            if(!string.IsNullOrEmpty(seed) && Directory.Exists(seed)){
                Guid itemGuid=new Guid("43826D1E-E718-42EE-BC55-A1E261C37BFE");
                if(SHCreateItemFromParsingName(seed,IntPtr.Zero,ref itemGuid,out initItem)==0 && initItem!=null)
                    dialog.SetFolder(initItem);
            }
            IntPtr hwnd=win!=null?new System.Windows.Interop.WindowInteropHelper(win).Handle:IntPtr.Zero;
            if(dialog.Show(hwnd)!=0)return null;
            dialog.GetResult(out resultItem);
            if(resultItem==null)return null;
            string selected;
            resultItem.GetDisplayName(0x80058000u,out selected);
            return selected;
        }finally{
            if(resultItem!=null)System.Runtime.InteropServices.Marshal.ReleaseComObject(resultItem);
            if(initItem!=null)System.Runtime.InteropServices.Marshal.ReleaseComObject(initItem);
            if(dialog!=null)System.Runtime.InteropServices.Marshal.ReleaseComObject(dialog);
        }
    }
    async Task ChangeStorage(){
        if(busy || !canChangeStorage)return;
        string picked;
        try{picked=PickFolder(storagePath);}
        catch(Exception ex){Info("无法打开目录选择框",ex.Message);return;}
        if(string.IsNullOrEmpty(picked))return;
        string normalized=IOPath.GetFullPath(picked);
        string root=IOPath.GetPathRoot(normalized);
        if(string.Equals(normalized,root,StringComparison.OrdinalIgnoreCase))
            normalized=IOPath.Combine(normalized,"ArkPatchData");
        string nextRoot=IOPath.Combine(normalized,"UniversalPreview");
        string nextBackup=IOPath.Combine(nextRoot,"Backups");
        if(!Ask("确认更改工作目录",
            "新目录："+normalized+"\n\n"+
            "各游戏补丁缓存将存放到：\n"+nextRoot+"\\<AppID>\n\n"+
            "恢复数据将存放到：\n"+nextBackup+"\\<AppID>\n\n"+
            "已有的历史备份和已完成记录不会自动移动。\n确定应用此目录吗？"))return;
        storageTarget=normalized;
        await Run("storage");
    }
    T UI<T>(string key) where T:FrameworkElement {return (T)page.FindName(key);}
    void Label(string key,string text) {UI<TextBlock>(key).Text=text;}
    Button Btn(string key) {return UI<Button>(key);}
    static string S(Map v,string k) {return (v!=null && v.ContainsKey(k)) ? Convert.ToString(v[k]) : "";}
    static double N(Map v,string k) {return (v!=null && v.ContainsKey(k)) ? Convert.ToDouble(v[k]) : 0;}
    static Map Child(Map v,string k) {return (v!=null && v.ContainsKey(k)) ? v[k] as Map : null;}
    static string Size(double n) {
        string[] units={"B","KiB","MiB","GiB","TiB"};int i=0;
        while(n>=1024 && i<4){n/=1024;i++;}
        return n.ToString(i==0?"0":(n>=100?"0.0":"0.00"))+" "+units[i];
    }
    static SolidColorBrush Paint(string hex){return (SolidColorBrush)new BrushConverter().ConvertFromString(hex);}
    static void Log(string line) {
        try{Directory.CreateDirectory(LogDir);
            File.AppendAllText(IOPath.Combine(LogDir,DateTime.Now.ToString("yyyy-MM-dd")+".log"),DateTime.Now.ToString("HH:mm:ss")+"  "+line+Environment.NewLine, Encoding.UTF8);
        } catch(IOException){} catch(UnauthorizedAccessException){}
    }
    void Scene(){
        Canvas sky=UI<Canvas>("Landscape");
        Action<string,string,double> draw=(path,color,a)=>sky.Children.Add(new ShapePath{Data=Geometry.Parse(path),Fill=Paint(color),Opacity=a});
        var rng=new Random(42);
        for (int i=0;i<55;i++) {
            int x=rng.Next(428,810),y=rng.Next(0,118);
            double s=rng.Next(1,3);
            var star=new Ellipse{Fill=Paint("#98E4DA"),Opacity=.18+rng.NextDouble()*.4,Width=s,Height=s};
            Canvas.SetLeft(star,x);Canvas.SetTop(star,y);sky.Children.Add(star);
        }
        foreach(int r in new int[]{56,80,109,143}){
            var arc=new Ellipse{Stroke=Paint("#ABF4EA"),StrokeThickness=.8,Opacity=.14,Width=2*r,Height=2*r};
            Canvas.SetLeft(arc,703-r);Canvas.SetTop(arc,81-r);sky.Children.Add(arc);
        }
        draw("M346,173 470,114 487,118 521,93 545,105 573,78 583,83 628,39 644,60 654,57 690,100 737,59 765,77 814,27 814,173 Z","#31988B",.40);
        draw("M573,78 583,83 628,39 644,60 654,57 676,84 651,67 638,76 628,53 619,74 619,64 585,94Z","#82C8B8",.42);
        draw("M409,173 508,136 543,142 578,114 626,130 655,112 702,129 748,98 771,106 814,72 V173Z","#134C55",.85);
        draw("M375,173 465,156 525,164 576,143 628,154 674,134 704,145 744,126 758,131 814,103 V173Z","#0D3945",1);
        for(int i=0;i<100;i++){
            int x=rng.Next(465,820),h=rng.Next(5,19),y=(int)(167-Math.Max(0,x-570)*.09-Math.Max(0,x-730)*.3+5*Math.Sin(x/24.0))+rng.Next(10);
            var tree=new ShapePath{Fill=Paint("#092F3A"),Data=Geometry.Parse("M0,1 L3,0 6,1 4.6,1 7,1.58 4.8,1.58 8,2.4 -2,2.4 1,1.58 -1,1.58 1.3,1 Z"),Stretch=Stretch.Fill,Width=h*.54,Height=h};
            Canvas.SetLeft(tree,x);Canvas.SetTop(tree,y-h);sky.Children.Add(tree);
        }
        draw("M404,173 L489,163 540,169 595,162 625,168 676,153 733,157 780,136 814,133 V173Z","#092F3A",1);
    }
    ArkLocal(bool test) {

        using(var stream=typeof(ArkLocal).Assembly.GetManifestResourceStream("Main.xaml")) page=(Grid)XamlReader.Load(stream);
        Scene();
        if(test)return;
        double scale=Math.Max(.45,Math.Min(1,Math.Min((SystemParameters.WorkArea.Height-54)/558,(SystemParameters.WorkArea.Width-30)/860)));
        win=new Window{Title="ArkPatch · 通用更新器",WindowStartupLocation=WindowStartupLocation.CenterScreen,
            SizeToContent=SizeToContent.WidthAndHeight, ResizeMode=ResizeMode.CanMinimize,
            Content=new Viewbox{Width=860*scale,Height=558*scale,Child=page}};
        win.Closing+=(s,e)=>{if(busy && !polling){e.Cancel=true; if(allowPause && !stopping && Ask("任务还在运行","要在下一个安全位置暂停吗？\n请等暂停完成后再关闭窗口。"))Pause();else if(!allowPause || stopping)Label("Note","请等当前步骤完成后再关闭。");}};
        refresh.Tick+=async(s,e)=>{
            if(busy || Games.IsDropDownOpen || mode=="resume")return;
            if(DateTime.UtcNow>=nextScan)await Run("catalog",true);
            else if(AutoCheck(mode))await Run("status",true);
        };
        win.Closed+=(s,e)=>refresh.Stop();
        Btn("Diagnostics").Click+=(s,e)=>ExportDiagnostic();
        Games.SelectionChanged+=async(s,e)=>{
            if(busy || Games.SelectedIndex<0)return;
            SelectGame();await Run("status");
        };
        Btn("Scan").Click+=async(s,e)=>await Run("catalog");
        win.Loaded+=async(s,e)=>await Run("catalog");
        Btn("Primary").Click+=async(s,e)=>{
            if(busy) {if(allowPause && !stopping)Pause();return;}
            if(appId=="")await Run("catalog");
            else if(mode=="available")await Run("plan");
            else if(mode=="repair")await Run(canRepair?"scan":"recheck");
            else if(rollingBack){
                if(Ask("继续上次回滚  ·  "+job,"将继续恢复到旧版并核对文件。请保持 Steam 和游戏关闭，保留恢复目录。确认继续回滚吗？"))await Run("rollback");
            }
            else if(mode=="resume" || mode=="continue"){
                if(Ask("继续任务  ·  "+gameTitle+"  ·  "+job,(mode=="resume"?"上次写入尚未提交。请保持 Steam 和游戏关闭，直到全部文件校验通过。":"请退出所有游戏，保持游戏更新暂停。缓存齐全时 Steam 可保持关闭。程序将完整复核旧版，缺少补丁时需要登录 Steam。")+"\n\n保留恢复材料。意外断电可能需要重新下载游戏。确认继续吗？"))await Run("continue");
            } else await Run("status");
        };
        Btn("Help").Click+=(s,e)=>Open(IOPath.Combine(Folder,"使用说明.txt"));
        Btn("Backups").Click+=(s,e)=>OpenBackups();
        Btn("Logs").Click+=(s,e)=>Open(LogDir);
        Btn("Report").Click+=(s,e)=>Report();
        Btn("Cache").Click+=async(s,e)=>{if(!busy && canCleanCache)await Run("cache");};
        Btn("Storage").Click+=async(s,e)=>{await ChangeStorage();};
    }
    void Open(string path) {
        try{Process.Start(new ProcessStartInfo(path){UseShellExecute=true});}catch(Exception ex){Info("未能打开",ex.Message);}
    }
    void Info(string title,string text){MessageBox.Show(win,text,title,MessageBoxButton.OK,MessageBoxImage.Information);}
    bool Ask(string title,string text){
        return MessageBox.Show(win,text,title,MessageBoxButton.YesNo,MessageBoxImage.Question,MessageBoxResult.No)==MessageBoxResult.Yes;
    }
    void Report(){
        if(record==null)return;
        Info("更新详情  ·  "+S(record,"stamp"),
            "版本   "+S(record,"before")+"   →   "+S(record,"after")+"\n\n"+
            "预计网络下载    "+Size(N(record,"network"))+"\n解压后的补丁    "+Size(N(record,"unpacked"))+
            "\n新增数据块        "+N(record,"blocks").ToString("N0")+" 个\n原地写入量        "+Size(N(record,"write"))+
            "\n整文件校验        "+S(record,"count")+" 个通过\n\n"+
            "恢复目录\n"+S(record,"backup")+"\n\n校验结果来自更新完成时的记录。写入量包含复用的旧数据，不等于下载量或额外占用。");
    }
    void Icon(string state){
        bool ok=state=="current",arrow=state=="available" || state=="continue",wait=state=="busy";
        UI<Ellipse>("StatusDisk").Fill=Paint(ok || arrow ? "#6DE8CD":(wait?"#A9DFEA":"#FFD387"));
        UI<ShapePath>("StatusIcon").Data=Geometry.Parse(ok?"M9,16 L14,21 L23,11":arrow?"M16,8 V22 M10,16 L16,22 L22,16":wait?"M16,8 V16 L21,19":"M16,9 V17 M16,22 V22.4");
    }
    void ActionButton(string name,bool enabled){
        Btn("Primary").Content=name;Btn("Primary").IsEnabled=enabled;
    }
    void Meter(bool active){
        UI<Grid>("Meter").Visibility=active?Visibility.Visible:Visibility.Collapsed;
        UI<StackPanel>("VersionRow").Visibility=active?Visibility.Collapsed:Visibility.Visible;
    }
    void Status(Map v){
        if(S(v,"appid")!=appId)throw new InvalidOperationException("游戏选择发生变化，请刷新游戏库。");
        diagnostic=DiagnosticText(v);
        Label("Target",S(v,"target")=="0" || S(v,"target")==""?"—":S(v,"target"));
        mode=S(v,"mode"); job=S(v,"job"); rollingBack=mode=="resume" && S(v,"rollback")=="True";
        canRepair=mode=="repair" && (S(v,"failureCode")=="chunk" || S(v,"failureCode")=="hash");
        canCleanCache=S(v,"canCleanCache")=="True";
        canChangeStorage=S(v,"canChangeStorage")=="True";
        bool steam=S(v,"steam")=="True";
        Label("Steam",mode=="path"?"Steam 未检查":steam?"Steam 正在运行":"Steam 已关闭");
        UI<Ellipse>("Dot").Fill=Paint(steam?"#0EAD83":"#91A7B0");
        Label("Title",S(v,"title"));Label("Detail",S(v,"detail"));Icon(mode);
        Label("Installed",S(v,"build")==""?"—":S(v,"build"));Label("Latest",S(v,"latest")==""?"—":S(v,"latest"));
        record=Child(v,"report");
        bool found=N(record,"count")>0;
        Btn("Report").IsEnabled=found;
        Label("Date",found?S(record,"stamp"):"—");Label("Before",found?S(record,"before"):"—");Label("After",found?S(record,"after"):"—");
        Label("Badge",found?"已完成":"暂无记录");
        Label("Save",found?"已完成此游戏的原地更新":"暂时没有可读取的更新记录");
        Label("Network",found?Size(N(record,"network")):"—");Label("Blocks",found?N(record,"blocks").ToString("N0"):"—");
        Label("Files",found?S(record,"count")+" / "+S(record,"count"):"—");
        backupPath=S(v,"backupPath");
        cachePath=S(v,"cachePath");
        storagePath=S(v,"storagePath");
        if(cachePath!="")UI<Grid>("Rowcache").ToolTip="补丁缓存目录："+cachePath;
        if(backupPath!="")UI<Grid>("Rowbackup").ToolTip="恢复数据目录："+backupPath;
        foreach(string drive in new[]{"game","cache","backup"}){
            var d=Child(Child(v,"disks"),drive);
            Label("Drive"+drive,S(d,"drive"));
            double free=N(d,"free"),total=N(d,"total");
            Label("Free"+drive,total==0?"不可用":Size(free));
            UI<Border>("Bar"+drive).Width=total>0?Math.Min(306,306*free/total):0;
        }
        string info="游戏库自动扫描  ·  "+pendingCount+" 个待更新";
        if(AutoCheck(mode))info+="  ·  15 秒复查";
        if((mode=="available" || mode=="continue" || mode=="same") && N(v,"stageBytes")>0){
            info="Steam 预计下载 "+Size(N(v,"download"))+"  ·  暂存量 "+Size(N(v,"stageBytes"));
        }
        if(mode=="path" || mode=="branch")info="可导出脱敏诊断，请保留已有恢复材料";
        if(mode=="peer")info="请保持 Steam 和游戏关闭，用原版本完成恢复";
        if(mode=="repair")info=(canRepair?"先扫描差异，确认后按块修复并继续更新":"已保留补丁缓存  ·  复查只读取该文件，可导出诊断");
        Label("Note",mode=="resume"?"写入尚未完成，请保持 Steam 关闭":info);
        Meter(false);
        ActionButton(canRepair?"扫描修复":mode=="repair"?"复查该文件":mode=="available"?"计算更新方案":mode=="continue"?"继续更新":rollingBack?"继续回滚":mode=="resume"?"恢复写入":"重新检查",true);
    }
    void Progress(Map v){
        phase=S(v,"stage");
        allowPause=!stopping && S(v,"canPause")=="True";
        Label("Title",phase);Icon("busy");
        Label("Detail",S(v,"detail"));
        double total=N(v,"total"),done=N(v,"done"),speed=N(v,"speed");
        Meter(total>0);
        double part=total>0?Math.Min(1,done/total):0;
        UI<Border>("Fill").Width=350*part;
        Label("Rate",(part*100).ToString("0.0")+"%"+(speed>0?"  ·  "+Size(speed)+"/s":""));
        ActionButton(stopping?"等待暂停…":allowPause?"安全暂停":"处理中…",allowPause);
        if(!stopping){
            bool writing=phase=="原地修复旧版" || phase=="原地写入" || phase=="整文件回读" || phase=="准备写入" || phase=="写入前复核" || phase=="写入新增文件";
            Label("Note",phase=="退出 Steam"?"如 Steam 未自动退出，可直接右键托盘手动退出，关闭后会自动继续":phase=="复查问题文件"?"仅检查该文件，不会下载或写入游戏":phase=="原地写入"?"请勿启动 Steam 或强行关机，可点安全暂停":writing?"请勿启动 Steam，也不要关机":"请勿同时在 Steam 里启动游戏或更新");
        }
        if(phase=="退出 Steam"){
            Label("Steam","等待 Steam 退出");UI<Ellipse>("Dot").Fill=Paint("#E29C38");
        }
        if(phase=="写入前复核" || phase=="原地写入" || phase=="检查离线缓存"){
            Label("Steam","Steam 已关闭");UI<Ellipse>("Dot").Fill=Paint("#91A7B0");
        }
    }
    void Pause(){
        try{
            File.WriteAllText(IOPath.Combine(Data,request+".pause"),"pause");
            stopping=true;allowPause=false;ActionButton("等待暂停…",false);
            Label("Note","正在等待安全位置，请保持窗口开启");
        }catch(Exception ex){Info("发送暂停请求失败",ex.Message);}
    }
    ProcessStartInfo Command(string action){
        if(!File.Exists(Python))throw new InvalidOperationException("找不到 Python 运行环境。请完整解压便携包，或参考使用说明安装 Python 3.13。");
        string arg=action;
        if(action=="plan" || action=="apply" || action=="continue" || action=="rollback" || action=="recheck" || action=="scan" || action=="repair"){
            if(!Regex.IsMatch(job,@"^[0-9]+-[0-9]+$"))throw new InvalidOperationException("任务编号无效，请重新检查。");
            arg+=" "+job;
            if(action=="apply" || action=="repair"){
                if(!Regex.IsMatch(approval,"^[0-9a-f]{64}$"))throw new InvalidOperationException("请先计算更新方案。");
                arg+=" "+approval;
            }
        }else if(action=="clean"){
            if(!Regex.IsMatch(cacheBuild,"^[0-9]+$"))throw new InvalidOperationException("请重新检查缓存版本。");
            arg+=" "+cacheBuild;
        }
        var psi=new ProcessStartInfo(Python,"-E -s -B -X utf8 -u bridge.py "+arg){
            WorkingDirectory=Work,UseShellExecute=false,CreateNoWindow=true,
            RedirectStandardOutput=true,RedirectStandardError=true,StandardOutputEncoding=Encoding.UTF8,StandardErrorEncoding=Encoding.UTF8
        };
        if(action!="catalog" && action!="storage" && !Regex.IsMatch(appId,@"\A[1-9][0-9]{0,9}\z"))throw new InvalidOperationException("请先选择游戏。");
        if(action=="catalog" || action=="storage")psi.EnvironmentVariables.Remove("ARKPATCH_APPID");
        else psi.EnvironmentVariables["ARKPATCH_APPID"]=appId;
        psi.EnvironmentVariables["ARK_LOCAL_REQUEST"]=request;
        if(action=="storage")psi.EnvironmentVariables["ARKPATCH_STORAGE_TARGET"]=storageTarget;
        else psi.EnvironmentVariables.Remove("ARKPATCH_STORAGE_TARGET");
        return psi;
    }
    async Task<Map> Read(string action,bool background){
        Map last=null;
        if(!background)Log("运行 "+action);
        using(var process=Process.Start(Command(action))){
            var errors=process.StandardError.ReadToEndAsync();
            string line;
            while((line=await process.StandardOutput.ReadLineAsync())!=null){
                if(!line.StartsWith("@@")){Log(line);continue;}
                Map item;
                try{item=json.Deserialize<Map>(line.Substring(2));}
                catch(ArgumentException){Log("收到无法解析的进度消息");continue;}
                if(S(item,"event")=="progress"){Progress(item);continue;}
                if(action!="catalog" && (!background || S(item,"event")!="status"))Log(line);
                last=item;
            }
            string err=await errors;
            if(err.Length>0)Log(err);
            await Task.Run(()=>process.WaitForExit());
            if(last==null || (process.ExitCode!=0 && S(last,"event")!="error" && S(last,"event")!="paused"))
                throw new InvalidOperationException("后台未正常结束。请保留缓存和备份，查看运行日志。写入中断时请保持 Steam 关闭。");
        }
        return last;
    }
    string RepairPlan(Map v){
        return "版本   "+job.Replace("-","   →   ")+"\n"+
            N(v,"files")+" 个旧文件中有 "+N(v,"blocks").ToString("N0")+" 处数据与 Steam 清单不符。\n"+
            S(v,"examples")+(N(v,"files")>3?"\n…":"")+
            "\n\n需补 "+N(v,"missing").ToString("N0")+" 个不同的旧版块，解压后 "+Size(N(v,"unpacked"))+
            "。\n另需恢复空间 "+Size(N(v,"backup"))+"。"+
            (N(v,"extra")>0?"Steam 所在盘另预留 "+Size(N(v,"extra"))+"。":"")+
            "\n以上仅为修复部分，正常更新仍按原方案进行。"+
            "\n\n差异可能来自汉化或本地修改。程序会将被替换的字节备份到恢复目录的 pre-repair 文件夹，随后还原官方内容。请另存重要修改。"+
            "\n\n请退出游戏并暂停 Steam 更新。缺块时需登录 Steam。下载后将退出 Steam，修复并校验旧版，再继续原地更新。中断可能需要重新下载。确定继续吗？";
    }
    string Plan(Map v){
        var sizes=Child(v,"space");
        return gameTitle+"   ·   App ID "+appId+"\n版本   "+job.Replace("-","   →   ")+"\n新增 "+N(v,"created")+" 个文件，修改 "+N(v,"modified")+" 个，移除 "+N(v,"deleted")+" 个。\n新增 "+N(v,"blocks").ToString("N0")+" 个数据块。\n预计下载 "+Size(N(v,"network"))+"，磁盘写入 "+Size(N(v,"write"))+"。\n\n"+
            "预计新增空间（恢复盘另留 3 GiB，其余盘各 2 GiB）\n"+
            (N(sizes,"steam")>0?"Steam 盘临时预留   "+Size(N(sizes,"steam"))+"\n":"")+
            "下载缓存       "+Size(N(sizes,"cache"))+"\n恢复数据      "+Size(N(sizes,"backup"))+"\n游戏增长       "+Size(N(sizes,"game"))+"\n恢复目录       "+backupPath+
            "\n\n请保存并退出所有游戏，保持 Steam 登录并暂停所选游戏更新。下载和校验完成后，补丁器会正常退出 Steam，校验写入后再启动它。"+
            "\n\n恢复材料不含完整游戏。断电或强行中止可能需要重新下载。确定开始吗？";
    }
    async Task Run(string action,bool background=false){
        if(busy)return;
        refresh.Stop();
        busy=true;polling=background;
        Games.IsEnabled=Btn("Scan").IsEnabled=false;
        try{
            while(action!=null){
                string next=null;
                request=Guid.NewGuid().ToString("N");allowPause=false;stopping=false;
                if(!background){
                    Btn("Cache").IsEnabled=false;Btn("Report").IsEnabled=false;Btn("Storage").IsEnabled=false;
                    ActionButton("处理中…",false);
                    Label("Title",action=="storage"?"正在更改工作目录":action=="catalog"?"正在扫描 Steam 游戏库":action=="rollback"?"正在继续回滚":action=="scan"?"正在扫描旧版差异":action=="repair"?"正在核对修复方案":action=="recheck"?"正在复查问题文件":action=="status"?"正在检查本地版本":action=="cache"?"正在核对缓存清单":action=="clean"?"正在核对缓存内容":"正在准备更新");
                    Label("Detail","请稍候，窗口会显示当前进度。");Meter(false);Icon("busy");
                }
                var v=await Read(action,background);
                allowPause=false;
                string pauseFile=IOPath.Combine(Data,request+".pause");
                if(File.Exists(pauseFile))File.Delete(pauseFile);
                string kind=S(v,"event");
                switch(kind){
                    case "catalog": Catalog(v,background);next="status";break;
                    case "status": Status(v);break;
                    case "repairPlan":
                        approval=S(v,"approval");
                        next=!stopping && Ask("按块修复并继续更新",RepairPlan(v))?"repair":"status";
                        break;
                    case "rescanned":Info("旧版扫描通过","无需修复。可点击「继续更新」。");next="status";break;
                    case "plan": approval=S(v,"approval"); next=!stopping && Ask("确认原地更新", Plan(v))?"apply":"status";break;
                    case "cache":
                        cacheBuild=S(v,"build");
                        if(N(v,"count")<=0){Info("下载缓存","没有可清理的已完成补丁块。");next="status";}
                        else next=Ask("清理已完成的下载缓存","本次可清理 "+N(v,"count").ToString("N0")+" 个数据块，共 "+Size(N(v,"size"))+"。\n只会删除当前已完成版本的补丁块。恢复目录的存档、旧版数据和恢复记录都会保留。\n\n确定清理吗？")?"clean":"status";
                        break;
                    case "storage":
                        Info("工作目录已更新",S(v,"reset")=="True"?"已恢复默认存储位置。":"缓存和恢复目录已切换到：\n"+S(v,"storagePath")+"\n\n已有历史备份不会被自动移动。");
                        next="status";break;
                    case "cleaned":Info("清理完成","已清理 "+Size(N(v,"size"))+" 的下载缓存。");next="status";break;
                    case "rechecked":Info("单文件复查通过","未下载或写入游戏。继续更新前仍会完整校验旧版。");next="status";break;
                    case "rolledBack":Info("回滚完成","已恢复到版本 "+S(v,"build")+"。可打开 Steam 核对更新队列。");next="status";break;
                    case "completed":
                        next=Ask("原地更新完成",S(v,"count")+" 个文件已全部回读校验通过。\n已提交版本 "+S(v,"build")+"。可以打开 Steam。\n\n是否立即清理本次更新的下载缓存以释放空间？（恢复数据会保留）")?"cache":"status";
                        break;
                    case "paused":case "error":
                        if(action=="status" || action=="catalog")throw new InvalidOperationException(S(v,"message"));
                        bool mutating=action=="apply" || action=="continue" || action=="repair" || action=="rollback";
                        if(kind=="paused" || mutating)
                            Info(kind=="paused"?"已暂停":"任务已停止",S(v,"message")+"\n\n返回首页核对状态。如果显示写入未完成，请保持 Steam 关闭。");
                        else
                            Info("无法继续",S(v,"message"));
                        next="status";break;
                    default:throw new InvalidOperationException("没有收到预期的更新结果，请查看运行日志。");
                }
                action=next;
            }
        }catch(Exception ex){
            Log(ex.ToString());
            if(!diagnostic.Contains("lastError=1"))diagnostic+="lastError=1\r\n";
            mode="error";rollingBack=false;Meter(false);Icon(mode);Label("Title","暂时无法确认状态");
            Label("Detail",ex.Message);Label("Note","请保留恢复材料，查看运行日志");
            ActionButton("重新检查",true);
        }finally{
            polling=false;
            Btn("Scan").IsEnabled=Games.IsEnabled=mode!="resume";
            if(win.IsVisible && mode!="resume")refresh.Start();
            busy=false;allowPause=false;stopping=false;
            Btn("Cache").IsEnabled=canCleanCache;
            Btn("Storage").IsEnabled=canChangeStorage;
        }
    }

    static void Png(Visual visual,int w,int h,Stream output){
        var bmp=new RenderTargetBitmap(w,h,96,96,PixelFormats.Pbgra32);
        bmp.Render(visual);
        var encoder=new PngBitmapEncoder();encoder.Frames.Add(BitmapFrame.Create(bmp));encoder.Save(output);
    }
    // A documentation image made entirely from fixtures, including the disk usage.
    void Preview(){
        Catalog(new Map{{"games",new Map{{"3321460","Crimson Desert"},{"393380","Squad"}}},{"states",new Map{{"3321460","large"}}},{"selected","3321460"}});
        long gib=1073741824L;
        Status(new Map{
            {"appid","3321460"},{"stageBytes",136*gib},{"download",2*gib},{"steam",true},{"mode","available"},{"title","发现可用更新"},
            {"detail","先计算缺少的数据块和各盘空间，确认后才开始下载。"},
            {"build","20000100"},{"target","20000200"},{"latest","20000200"},
            {"report",new Map{
                {"before","20000000"},{"after","20000100"},{"stamp","示例数据"},
                {"count",12},{"blocks",1536},{"network",1342177280},{"saves",24}
            }},
            {"disks",new Map{
                {"game",new Map{{"drive","D:"},{"free",120*gib},{"total",512*gib}}},
                {"cache",new Map{{"drive","C:"},{"free",80*gib},{"total",256*gib}}},
                {"backup",new Map{{"drive","E:"},{"free",380*gib},{"total",512*gib}}}
            }}
        });
        page.Measure(new Size(860,558));
        page.Arrange(new Rect(0,0,860,558));page.UpdateLayout();
        using(var f=File.Create(IOPath.Combine(TestDir,"preview.png")))Png(page,860,558,f);
    }
    [STAThread] public static int Main(string[] args){
        bool test=args.Length==1 && args[0]=="--render-demo";
        bool smoke=args.Length==1 && args[0]=="--check-portable";
        try{
            var app=new Application();
            var instance=new ArkLocal(test || smoke);
            if(smoke){
                string sample=DiagnosticText(new Map{{"mode","mismatch"},{"target","222"},{"backupPath","PRIVATE"},{"steam","C:/PRIVATE"},{"latest","123\nPRIVATE"}});
                string failed=DiagnosticText(new Map{{"failureFile","pakchunk0-Windows.ucas"},{"failureCode","hash"},{"failureOffset",0}});
                if(!failed.Contains("failureFile=pakchunk0-Windows.ucas") || !failed.Contains("failureOffset=0") ||
                    !DiagnosticText(new Map{{"failureFile","中文文件"}}).Contains("failureFile=中文文件") ||
                    DiagnosticText(new Map{{"failureFile",@"..\PRIVATE"}}).Contains("PRIVATE") ||
                    DiagnosticText(new Map{{"failureFile",@"C:\PRIVATE\file.ucas"}}).Contains("PRIVATE"))return 10;
                if(sample.Contains("PRIVATE") || !sample.Contains("target=222") || !sample.Contains("mode=mismatch"))return 4;
                string queue=DiagnosticText(new Map{{"mode","same"},{"depotState","matched"},{"stagingState","empty"},{"stageBytes",250000000000L},{"downloaded",0},{"secret","PRIVATE"}});
                if(!AutoCheck("same") || !queue.Contains("depotState=matched") || !queue.Contains("stageBytes=250000000000") || queue.Contains("PRIVATE"))return 12;
                if(!AutoCheck("mismatch") || !AutoCheck("unknown") || !AutoCheck("manifest") || !AutoCheck("pending") || AutoCheck("resume") || AutoCheck("available"))return 5;
                if(Python!=IOPath.Combine(Folder,"runtime","python.exe"))return 2;
                instance.Catalog(new Map{{"games",new Map{{"393380","Squad"}}},{"selected","393380"}});
                instance.Catalog(new Map{{"games",new Map{{"3321460","Crimson Desert"},{"393380","Squad"}}},{"states",new Map{{"3321460","large"}}},{"selected","3321460"}},true);
                if(instance.appId!="393380" || instance.pendingCount!=1 || instance.gameTitle!="Squad")return 7;
                instance.Status(new Map{{"appid","393380"},{"mode","path"},{"pathRole","backup"},{"pathIssue","relative"},{"detail","PRIVATE"}});
                if(!instance.diagnostic.Contains("pathRole=backup") || !instance.diagnostic.Contains("pathIssue=relative") || instance.diagnostic.Contains("PRIVATE"))return 8;
                string branch=DiagnosticText(new Map{{"branch","custom"},{"BetaKey","PRIVATE"}});
                if(!branch.Contains("branch=custom") || branch.Contains("PRIVATE"))return 9;
                instance.request=Guid.NewGuid().ToString("N");
                instance.Status(new Map{{"appid","393380"},{"mode","repair"},{"failureCode","chunk"},{"job","111-222"}});
                instance.approval=new string('b',64);
                if(instance.Btn("Primary").Content.ToString()!="扫描修复" ||
                    !instance.Command("repair").Arguments.EndsWith("repair 111-222 "+instance.approval) ||
                    !instance.RepairPlan(new Map{{"blocks",2},{"missing",1},{"unpacked",4096}}).Contains("4.00 KiB"))return 11;
                instance.Status(new Map{{"appid","393380"},{"mode","available"},{"canCleanCache",true},{"canChangeStorage",true},{"storagePath",@"C:\PRIVATE"},{"job","111-222"}});
                if(!instance.canCleanCache || !instance.canChangeStorage || instance.diagnostic.Contains("PRIVATE"))return 15;
                instance.Status(new Map{{"appid","393380"},{"mode","resume"},{"rollback",true},{"canCleanCache",false},{"canChangeStorage",false},{"job","111-222"}});
                if(instance.Btn("Primary").Content.ToString()!="继续回滚" || instance.canCleanCache || instance.canChangeStorage || !instance.Command("rollback").Arguments.EndsWith("rollback 111-222"))return 13;
                instance.Status(new Map{{"appid","393380"},{"mode","resume"},{"job","111-222"}});
                if(instance.Btn("Primary").Content.ToString()!="恢复写入" || instance.rollingBack)return 14;
                instance.storageTarget=@"H:\PRIVATE\ArkPatchData";
                var storageCmd=instance.Command("storage");
                if(storageCmd.Arguments.Contains("PRIVATE") || storageCmd.EnvironmentVariables["ARKPATCH_STORAGE_TARGET"]!=instance.storageTarget)return 16;
                var check=instance.Command("status");
                if(check.EnvironmentVariables["ARKPATCH_APPID"]!="393380")return 6;
                check.Arguments="-E -s -B -X utf8 -c \"import bridge,sys; assert int(bridge.cfg.APP_ID)==393380 and sys.flags.isolated and sys.version_info[:2]==(3,13)\"";
                using(var process=Process.Start(check)){
                    process.StandardError.ReadToEnd();
                    process.WaitForExit();
                    return process.ExitCode;
                }
            }
            if(test){instance.Preview();return 0;}
            using(var singleton=new System.Threading.Mutex(false,@"Local\ArkLocal_2399830_v2")){
                try{if(!singleton.WaitOne(0)){MessageBox.Show("更新器已经打开，请切换到原来的窗口。","通用更新器");return 0;}}
                catch(System.Threading.AbandonedMutexException){}
                return app.Run(instance.win);
            }
        }catch(Exception ex){
            if(smoke)return 3;
            if(test) File.WriteAllText(IOPath.Combine(TestDir,"render-error.txt"),ex.ToString());
            else {Log(ex.ToString());MessageBox.Show(ex.Message,"更新器启动失败");}
            return 1;
        }
    }
}
