// Native temporary artwork only. All coordinates are document points; never change the view.
(function (rgb) {
  var palette = [
    [18,103,255], [250,49,92], [88,70,238], [0,182,151], [255,133,16], [161,62,236],
    [2,177,83], [0,172,239], [239,33,172], [0,172,179], [32,124,238], [132,70,232]
  ];
  var shape = [[0,0],[7,28],[12,20],[20,31],[26,26],[18,17],[28,14]];
  var white = [255,255,255];

  function path(group, points, fill, stroke, weight, opacity) {
    var item = group.pathItems.add();
    item.setEntirePath(points);
    item.filled = !!fill;
    item.stroked = !!stroke;
    if (fill) { item.closed = true; item.fillColor = rgb(fill); }
    if (stroke) { item.strokeColor = rgb(stroke); item.strokeWidth = weight; }
    item.opacity = opacity;
    return item;
  }
  function rectangle(x, y, w, h) {
    return [[x,y],[x+w,y],[x+w,y-h],[x,y-h],[x,y]];
  }

  function marker(layer, rank, unit, board, quick) {
    var color = palette[rank], group = layer.groupItems.add(), seen = [], age = 6;
    var origin = [board[0],board[1]], seed = [origin,[origin[0]+unit,origin[1]-unit]];
    var tip = null, badge = null, text = null, box = null, guide = null;
    // Each part shares its end point with the next, from faint tip to bright core.
    var tail = path(group, seed, null, color, .9*unit, 22);
    var mid = path(group, seed, null, color, 1.9*unit, 57);
    var near = path(group, seed, null, color, 3.2*unit, 94);
    var ring = path(group, seed, null, color, 1.6*unit, 80);
    if (quick) {
      box = path(group, seed, null, color, unit, 82);
      guide = path(group, seed, null, color, .8*unit, 40);
      try { guide.strokeDashes = [5*unit,4*unit]; } catch (noDashes) {}
    }
    if (rank < 3) {
      badge = path(group, rectangle(0,0,52*unit,21*unit), color, white, .8*unit, 100);
      text = layer.textFrames.pointText([0,0]);
      text.contents = "AI 0" + (rank+1);
      text.textRange.characterAttributes.size = 12*unit;
      text.textRange.characterAttributes.fillColor = rgb(white);
      text.move(group, ElementPlacement.PLACEATBEGINNING);
    }
    var arrow = path(group, [[0,0],[1,0],[1,1]], color, white, 1.3*unit, 100);

    function hide() {
      seen = []; age = 6;
      if (quick) { box.hidden = true; guide.hidden = true; }
      group.hidden = true;
    }
    function remember(p) {
      var last = seen[seen.length-1];
      if (last && last[0] === p[0] && last[1] === p[1]) return;
      seen.push([p[0],p[1]]);
      if (seen.length > 19) seen.shift();
    }
    function move(point, click, anchor, vertices) {
      group.hidden = false;
      var x=point[0], y=point[1], i, points=[], scale=unit*(click ? .83 : 1);
      if (click) { age = 0; tip = [x,y]; }
      var sx = x+30*unit>board[2] ? -1 : 1, sy = y-33*unit<board[3] ? -1 : 1;
      for (i=0;i<shape.length;i+=1) points.push([x+shape[i][0]*scale*sx,y-shape[i][1]*scale*sy]);
      arrow.setEntirePath(points);
      arrow.closed = true;
      if (text) {
        var left = x+77*unit>board[2] ? x-64*unit : x+18*unit;
        var top = y-54*unit<board[3] ? y+28*unit : y-29*unit;
        badge.setEntirePath(rectangle(left,top,52*unit,21*unit));
        badge.closed = true;
        text.position = [left+11*unit,top-4*unit];
      }
      if (vertices) {
        for (i=Math.max(0,vertices.length-19);i<vertices.length;i+=1) remember(vertices[i]);
      }
      var prior=seen[seen.length-1];
      if (prior && prior[0]===x && prior[1]===y && !vertices && seen.length>1) seen.shift();
      remember(point);
      var n=seen.length, middle=Math.max(0,n-5), far=Math.max(0,n-12);
      near.hidden = n<2;
      mid.hidden = middle===0;
      tail.hidden = far===0;
      if (n>1) near.setEntirePath(seen.slice(middle));
      if (middle) mid.setEntirePath(seen.slice(far,middle+1));
      if (far) tail.setEntirePath(seen.slice(0,far+1));
      ring.hidden = age>=6;
      if (age<6) {
        var radius = unit*(4+19*(1-Math.pow(1-age/6,3)));
        points = [];
        for (i=0;i<20;i+=1) {
          var theta = Math.PI*i/10;
          points.push([tip[0]+Math.cos(theta)*radius,tip[1]+Math.sin(theta)*radius]);
        }
        ring.setEntirePath(points); ring.closed=true;
        ring.opacity=80*(1-age/6);
        age+=1;
      }
      if (quick) {
        box.hidden = guide.hidden = !anchor;
        if (anchor) {
          box.setEntirePath(rectangle(anchor[0],anchor[1],x-anchor[0],anchor[1]-y));
          guide.setEntirePath([[board[0],y],[x,y],[x,board[1]]]);
        }
      }
    }
    hide();
    return {group:group, move:move, hide:hide, color:color};
  }

  function limits(atom, map) {
    if (atom.kind==="text") {
      var p=map(atom.text.position);
      return [p,p];
    }
    var x=Infinity,y=Infinity,r=-Infinity,b=-Infinity;
    for (var j=0;j<atom.subpaths.length;j+=1) {
      var contour = atom.subpaths[j].points;
      for (var k=0;k<contour.length;k+=1) {
        var a=contour[k].a;
        x=Math.min(x,a[0]);y=Math.min(y,a[1]);r=Math.max(r,a[0]);b=Math.max(b,a[1]);
      }
    }
    return isFinite(x) ? [map([x,y]),map([r,b])] : null;
  }

  // All cues live in the disposable layer. Only draw the menu for a real
  // upcoming object. Never dispatch an Illustrator menu command or a key.
  function menuCue(layer, board, unit, atom) {
    var u=Math.min(unit,(board[2]-board[0])/340,(board[1]-board[3])/184);
    if (u<unit*.52) return null;
    var x=(board[2]+board[0])/2-155*u, y=board[1]-7*u;
    var blue=[28,101,218], ink=[39,55,81], edge=[199,211,227];
    var title=layer.groupItems.add(), list=layer.groupItems.add();
    title.name="SU7_TOOL_BAR";
    list.name="SU7_TOOL_MENU";
    var paint=atom.paintParts && atom.paintParts[0];
    var which=atom.kind==="text" ? 2 : (paint && paint.stroked && !paint.filled ? 1 : 0);
    var tabs=["Path", "Stroke", "Type"], labels=[
      ["Draw path","Fill","Outline"],
      ["Line","Contour","Width"],
      ["Point type","Size","Color"]
    ][which];
    var row=which===0 && paint && paint.filled ? 1 : 0;
    function at(a,b) {return [x+a*u,y-b*u];}
    function rect(g,a,b,w,h,fill,outline) {
      return path(g,rectangle(x+a*u,y-b*u,w*u,h*u),fill,outline,.8*u,100);
    }
    function caption(g,a,b,s,shade) {
      var t=layer.textFrames.pointText(at(a,b));
      t.contents=s;
      t.textRange.characterAttributes.size=13*u;
      t.textRange.characterAttributes.fillColor=rgb(shade);
      t.move(g,ElementPlacement.PLACEATBEGINNING);
    }
    rect(title,0,0,310,36,white,edge);
    rect(title,6,5,45,26,blue,null);
    caption(title,16,23,"SU7",white);
    var i, start;
    for (i=0;i<3;i+=1) {
      start=57+83*i;
      if (i===which) rect(title,start,4,79,28,[230,240,255],null);
      caption(title,start+9,23,tabs[i],i===which ? blue : ink);
      path(title,[at(start+62,16),at(start+70,16),at(start+66,20)],ink,null,0,100);
    }
    var left=Math.min(170,57+which*83);
    rect(list,left,36,140,104,white,edge);
    var wash=rect(list,left+5,42+row*31,130,29,[222,237,255],null);
    for (i=0;i<3;i+=1) {
      var swatch=(which===0 && i===1 && paint && paint.fillColor && paint.fillColor.length===3)
          ? paint.fillColor : (i===row ? blue : white);
      rect(list,left+13,51+i*31,11,11,swatch,blue);
      caption(list,left+33,61+i*31,labels[i],i===row ? blue : ink);
    }
    list.hidden=true;
    return {
      button:at(95+which*83,18), target:at(left+66,56+row*31),
      stage:function(step,open,choose,leave) {
        if (step===open) list.hidden=false;
        if (step===choose) wash.fillColor=rgb([189,218,255]);
        if (step===leave) list.hidden=true;
        if (step===leave+3) title.hidden=true;
      },
      hide:function(){list.hidden=true;title.hidden=true;}
    };
  }

  function bendTo(from, to, t, arc) {
    var q=t*t*(3-2*t), bend=arc*4*q*(1-q), dx=to[0]-from[0],dy=to[1]-from[1];
    return [from[0]+dx*q-dy*bend,from[1]+dy*q+dx*bend];
  }

  function batch(doc, board, map, total, cancelFile, batchName) {
    var unit=.83/Math.max(.001,doc.activeView.zoom);
    var previous=doc.activeLayer, layer=doc.layers.add(), pointers=[], last=[];
    var center=[(board[0]+board[2])/2,(board[1]+board[3])/2];
    var dense=total>600, travel=dense ? 3 : (total>100 ? 7 : 14);
    var drag=dense ? 2 : (total>100 ? 5 : 10);
    var label=String(batchName || "").match(/_(\d+)$/);
    var batchNumber=label ? parseInt(label[1],10) : 0;
    var showTool=batchNumber % Math.max(1,Math.ceil(total/420))===0;
    try { layer.name="SU7_CURSOR_PREVIEW"; }
    catch (error) { close(); throw error; }
    function wave(atoms) {
      var frames=[], first=null, i, k;
      for (i=0;i<atoms.length;i+=1) {
        var rect=limits(atoms[i],map);
        if (rect) {frames.push(rect);if (first===null) first=atoms[i];}
      }
      if (!frames.length) return true;
      for (i=pointers.length;i<frames.length;i+=1) pointers.push(marker(layer,i,unit,board,true));
      for (i=frames.length;i<pointers.length;i+=1) pointers[i].hide();
      var menu=!last.length && showTool ? menuCue(layer,board,unit,first) : null;
      var travelTicks=menu ? (dense ? 15 : (total>100 ? 23 : 34)) : travel;
      var open=Math.round(travelTicks*.32), choose=Math.round(travelTicks*.54);
      var leave=Math.round(travelTicks*.66);
      if (menu) pointers[0].group.zOrder(ZOrderMethod.BRINGTOFRONT);
      for (k=0;k<=travelTicks+drag;k+=1) {
        if (cancelFile && cancelFile.exists) return false;
        if (menu) menu.stage(k,open,choose,leave);
        for (i=0;i<frames.length;i+=1) {
          var start=last[i] || center, a=frames[i][0], b=frames[i][1];
          var t=k<=travelTicks ? k/travelTicks : (k-travelTicks)/drag;
          var q=t*t*(3-2*t), p, anchor=null, visiting=menu && i===0;
          if (k<=travelTicks) {
            if (visiting) {
              if (k<=open) p=bendTo(start,menu.button,k/open,.19);
              else if (k<=choose) p=bendTo(menu.button,menu.target,(k-open)/(choose-open),.075);
              else if (k<=leave) p=menu.target;
              else p=bendTo(menu.target,a,(k-leave)/(travelTicks-leave),-.22);
            } else p=bendTo(start,a,t,(i%2 ? 1 : -1)*(.15+(i%3)*.054));
            if (!visiting && !last[i]) {
              var angle=2*Math.PI*i/frames.length-Math.PI/2, spread=q*(1-q);
              p[0]+=Math.cos(angle)*(board[2]-board[0])*.52*spread;
              p[1]+=Math.sin(angle)*(board[1]-board[3])*.74*spread;
            }
            p[0]=Math.max(board[0],Math.min(board[2],p[0]));
            p[1]=Math.max(board[3],Math.min(board[1],p[1]));
          } else {
            p=[a[0]+(b[0]-a[0])*q,a[1]+(b[1]-a[1])*q];
            if (b[0]-a[0]>8*unit && a[1]-b[1]>5*unit) anchor=a;
          }
          pointers[i].move(p,k===travelTicks || !!(visiting && (k===open || k===choose)),anchor);
        }
        app.redraw();
        if (!dense) $.sleep(12);
      }
      if (menu) menu.hide();
      for (i=0;i<frames.length;i+=1) {
        last[i]=frames[i][1];
        pointers[i].hide();
      }
      return true;
    }
    function close() {
      try { layer.remove(); }
      finally { doc.activeLayer=previous; app.redraw(); }
    }
    return {wave:wave,close:close};
  }
  return {marker:marker,batch:batch,count:palette.length};
});
