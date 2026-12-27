#requires -Version 5.1
# Windows PowerPoint UI Automation. The caller supplies the HWND of its own
# isolated editor copy. Never issue global input or search another application.
param([long]$Editor, [int]$OfficeProcess)
$ErrorActionPreference = 'Stop'
[Console]::OutputEncoding = [Text.UTF8Encoding]::new($false)
Add-Type -AssemblyName UIAutomationClient,UIAutomationTypes,WindowsBase
Add-Type -ReferencedAssemblies UIAutomationClient,UIAutomationTypes,WindowsBase -TypeDefinition @'
using System;
using System.Collections;
using System.Collections.Generic;
using System.Diagnostics;
using System.Runtime.InteropServices;
using System.Text;
using System.Threading;
using System.Windows.Automation;
using AE = System.Windows.Automation.AutomationElement;

public sealed class PowerPointControls {
  [StructLayout(LayoutKind.Sequential)]
  struct Rect { public int X,Y,R,B; }
  delegate bool EnumProc(IntPtr h,IntPtr param);
  [DllImport("user32.dll")] static extern bool EnumWindows(EnumProc cb,IntPtr param);
  [DllImport("user32.dll")] static extern IntPtr GetForegroundWindow();
  [DllImport("user32.dll")] static extern int GetWindowThreadProcessId(IntPtr h,out int id);
  [DllImport("user32.dll")] static extern IntPtr GetWindow(IntPtr h,int kind);
  [DllImport("user32.dll")] static extern bool GetWindowRect(IntPtr h,out Rect r);
  [DllImport("user32.dll")] static extern bool IsWindowVisible(IntPtr h);
  [DllImport("user32.dll")] static extern int GetClassName(IntPtr h,StringBuilder b,int n);
  [DllImport("user32.dll")] static extern bool PostMessage(IntPtr h,int msg,IntPtr w,IntPtr l);
  [DllImport("user32.dll")] static extern IntPtr SetThreadDpiAwarenessContext(IntPtr c);
  readonly IntPtr editor;
  readonly int pid;
  readonly AE root;
  readonly Dictionary<string,AE> controls = new Dictionary<string,AE>();
  readonly List<AE> items = new List<AE>();
  IntPtr popup;
  string active;
  static string ClassName(IntPtr h) {
    var b = new StringBuilder(100);
    GetClassName(h,b,b.Capacity);
    return b.ToString();
  }
  bool Owned(IntPtr h) {
    int actual;
    return h != IntPtr.Zero && IsWindowVisible(h) && GetWindowThreadProcessId(h,out actual) != 0 && actual == pid;
  }
  bool Menu(IntPtr h) {
    return Owned(h) && h!=editor && GetWindow(h,4)==editor && ClassName(h)=="Net UI Tool Window";
  }
  bool Focused() {
    return GetForegroundWindow()==editor && Owned(editor) && ClassName(editor)=="PPTFrameClass";
  }
  IntPtr FindMenu() {
    IntPtr result=IntPtr.Zero;
    EnumWindows(delegate(IntPtr h,IntPtr unused) {
      if (!Menu(h)) return true;
      Rect r;
      if (!GetWindowRect(h,out r) || r.R-r.X<40 || r.B-r.Y<36) return true;
      result=h;
      return false;
    }, IntPtr.Zero);
    return result;
  }
  public PowerPointControls(long window,int process) {
    editor=(IntPtr)window;
    pid=process;
    if(!Owned(editor) || ClassName(editor)!="PPTFrameClass" ||
       !String.Equals(Process.GetProcessById(pid).ProcessName,"POWERPNT",StringComparison.OrdinalIgnoreCase))
      throw new InvalidOperationException("Expected an isolated PowerPoint editor");
    try { SetThreadDpiAwarenessContext(new IntPtr(-4)); } catch (EntryPointNotFoundException) {}
    root=AE.FromHandle(editor);
  }
  static string Kind(string cls,string name) {
    name=name.Trim().Replace("&","").ToLowerInvariant();
    if(cls=="NetUIRibbonTab" && (name=="home"||name=="开始"||name=="常用")) return "home";
    if(cls=="NetUISimpleButton" && (name=="shapes"||name=="形状"||name=="圖案")) return "shape";
    if(cls=="NetUIAnchor" && (name=="arrange"||name=="排列"||name=="排列物件")) return "arrange";
    if(cls=="NetUISplitButtonAnchor") {
      if(name=="shape fill"||name=="形状填充"||name=="圖案填滿") return "fill";
      if(name=="shape outline"||name=="形状轮廓"||name=="圖案外框") return "outline";
    }
    if(cls=="NetUIComboboxAnchor") {
      if(name=="font size"||name=="字号"||name=="字型大小") return "size";
      if(name=="font"||name=="字体"||name=="字型") return "font";
    }
    return "";
  }
  static CacheRequest Request(){
    var c=new CacheRequest();
    c.TreeScope=TreeScope.Element;
    c.Add(AE.NameProperty);
    c.Add(AE.ClassNameProperty);
    c.Add(AE.BoundingRectangleProperty);
    c.Add(AE.IsOffscreenProperty);
    return c;
  }
  void Locate(){
    controls.Clear();
    string[] classes={"NetUIRibbonTab","NetUISimpleButton","NetUIAnchor","NetUISplitButtonAnchor","NetUIComboboxAnchor"};
    var filters=new List<Condition>();
    foreach(var value in classes) filters.Add(new PropertyCondition(AE.ClassNameProperty,value));
    using(Request().Activate()){
      foreach(AE e in root.FindAll(TreeScope.Descendants,new OrCondition(filters.ToArray()))){
        var a=e.Cached;
        string key=Kind(a.ClassName,a.Name);
        if(key==""||a.IsOffscreen||a.BoundingRectangle.IsEmpty||controls.ContainsKey(key)) continue;
        controls.Add(key,e);
      }
    }
  }
  static int[] Center(AE e,string key){
    var r=e.Current.BoundingRectangle;
    if(r.IsEmpty||r.Width<2||r.Height<2)return null;
    double x=r.X+r.Width*.5;
    if(key=="size"||key=="font"||key=="fill"||key=="outline") x=r.Right-Math.Min(9,r.Width*.16);
    return new int[]{(int)x,(int)(r.Y+r.Height*.5)};
  }
  public object Discover(){
    if(!Focused()) return new {error="unfocused"};
    Locate();
    AE home;
    if(controls.TryGetValue("home",out home) && Focused()){
      var tab=(SelectionItemPattern)home.GetCurrentPattern(SelectionItemPattern.Pattern);
      if(!tab.Current.IsSelected){tab.Select();Thread.Sleep(120);Locate();}
    }
    var result=new Dictionary<string,int[]>();
    foreach(var pair in controls) {
      int[] point=Center(pair.Value,pair.Key);
      if(point!=null && pair.Key!="home")result[pair.Key]=point;
    }
    return new {buttons=result};
  }
  public object Open(string key) {
    AE control;
    if(key=="home"||!controls.TryGetValue(key,out control)||!Focused()||FindMenu()!=IntPtr.Zero)
      return new {error="not_available"};
    if(!control.Current.IsEnabled||control.Current.IsOffscreen||
       Kind(control.Current.ClassName,control.Current.Name)!=key) return new {error="disabled"};
    var opener=(ExpandCollapsePattern)control.GetCurrentPattern(ExpandCollapsePattern.Pattern);
    if(!Focused())return new {error="focus_changed"};
    opener.Expand();
    for(int i=0;i<32;i++){
      popup=FindMenu();
      if(Menu(popup))break;
      Thread.Sleep(10);
    }
    if(!Menu(popup))return new {error="no_office_popup"};
    active=key;
    Rect box;
    GetWindowRect(popup,out box);
    var rows=new List<object>();
    items.Clear();
    // Office exposes the popup's accessible children below the editor, not
    // necessarily below AutomationElement.FromHandle(the floating window).
    var list = root.FindAll(TreeScope.Descendants,new PropertyCondition(AE.ClassNameProperty,"NetUIToolWindow"));
    foreach(AE panel in list){
      var rect=panel.Current.BoundingRectangle;
      if(rect.IsEmpty||Math.Abs(rect.X-box.X)>5||Math.Abs(rect.Y-box.Y)>5) continue;
      using(Request().Activate()){
        foreach(AE item in panel.FindAll(TreeScope.Descendants,
              new PropertyCondition(AE.ClassNameProperty,"NetUIGalleryButton"))){
          var a=item.Cached;
          var r=a.BoundingRectangle;
          if(a.IsOffscreen||r.IsEmpty||r.Width<3||r.Height<3||
             r.X<box.X||r.Y<box.Y||r.Right>box.R||r.Bottom>box.B)continue;
          if(items.Count>=300) break;
          items.Add(item);
          rows.Add(new object[]{a.Name.Split('\n')[0],(int)(r.X+r.Width/2),(int)(r.Y+r.Height/2)});
        }
      }
      break;
    }
    return new {handle=popup.ToInt64(), bounds=new int[]{box.X,box.Y,box.R,box.B},rows=rows};
  }
  // Only apply an exact font size to the selected temporary text box.
  // Never invoke shape insertion, grouping or file UI.
  public object Size(int row,string name){
    if(active!="size"||row<0||row>=items.Count||!Menu(popup)||GetForegroundWindow()!=popup)
      return new {applied=false};
    double size;
    if(!Double.TryParse(name,System.Globalization.NumberStyles.AllowDecimalPoint,
        System.Globalization.CultureInfo.InvariantCulture,out size)||size<1||size>4000)
      return new {applied=false};
    AE e=items[row];
    if(e.Current.Name!=name||!e.Current.IsEnabled||e.Current.IsOffscreen||
       e.Current.ClassName!="NetUIGalleryButton") return new {applied=false};
    ((InvokePattern)e.GetCurrentPattern(InvokePattern.Pattern)).Invoke();
    return new {applied=true};
  }
  // No custom swatch or approximate color. Restrict this to the literal
  // white background swatch on a temporary white rectangle.
  public object White(int row){
    if(active!="fill"||row<0||row>=items.Count||!Menu(popup)||GetForegroundWindow()!=popup)
      return new {applied=false};
    AE e=items[row];
    string name=e.Current.Name.Trim().ToLowerInvariant();
    if((name!="白色, 背景 1" && name!="white, background 1")||
       !e.Current.IsEnabled||e.Current.IsOffscreen||e.Current.ClassName!="NetUIGalleryButton")
      return new {applied=false};
    ((InvokePattern)e.GetCurrentPattern(InvokePattern.Pattern)).Invoke();
    return new {applied=true};
  }
  public object Close(){
    if(Menu(popup)){
      // Some gallery controls report Collapsed while open. Calling Collapse
      // a second time can reopen them. Cancel only our own specific popup.
      PostMessage(popup,0x001F,IntPtr.Zero,IntPtr.Zero);
      for(int i=0;i<30&&Menu(popup);i++) Thread.Sleep(10);
    }
    bool closed=!Menu(popup);
    if(closed)popup=IntPtr.Zero;
    active=null;
    items.Clear();
    return new {closed=closed};
  }
}
'@
$bridge=[PowerPointControls]::new($Editor,$OfficeProcess)
try {
    while ($null -ne ($command=[Console]::ReadLine())) {
        if ($command -eq 'quit') { break }
        $fields=$command.Split(' ')
        try {
            $result=switch ($fields[0]) {
                'discover' { $bridge.Discover() }
                'open' { $bridge.Open($fields[1]) }
                'size' { $bridge.Size([int]$fields[1],$fields[2]) }
                'white' { $bridge.White([int]$fields[1]) }
                'close' { $bridge.Close() }
                default { @{error='invalid_request'} }
            }
            [Console]::WriteLine(($result | ConvertTo-Json -Depth 6 -Compress))
        } catch {
            $null=$bridge.Close()
            [Console]::WriteLine('{"error":"control_unavailable"}')
        }
        [Console]::Out.Flush()
    }
} finally {
    $null=$bridge.Close()
}
