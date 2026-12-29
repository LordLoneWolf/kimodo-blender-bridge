# SPDX-License-Identifier: GPL-3.0-or-later
bl_info={"name":"Kimodo Path Director","version":(2,2,0),"blender":(4,0,0),"category":"Animation","location":"3D View > Sidebar > Kimodo"}
import bpy, math, json, subprocess, time, os, bisect
from pathlib import Path
from mathutils import Vector
from mathutils.geometry import intersect_line_plane, interpolate_bezier
from bpy_extras import view3d_utils as vu
from bpy.props import FloatProperty, PointerProperty, BoolProperty, StringProperty
from bpy.types import Operator,Panel,PropertyGroup

def curve_only(self,o):return o.type=='CURVE'
from bpy.props import CollectionProperty,EnumProperty,IntProperty
actions=['Auto','Walk','Accelerate','Run','Jump','Vault','Step','Climb','Duck','Gap','Stairs','Recover','Stop','Block']
def choices(seq):return [(v,v,'') for v in seq]
class KPD_Section(PropertyGroup):
    end:FloatProperty(name='End %',min=.1,max=100,default=100)
    action:EnumProperty(items=choices(actions),name='Action')
    prompt:StringProperty(name='Prompt')
    seconds:FloatProperty(name='Seconds',default=3,min=.5,max=30)
    speed:FloatProperty(name='Speed m/s',default=2,min=.1,max=12)
    by_speed:BoolProperty(name='Use speed')
class KPD_Event(PropertyGroup):
    action:EnumProperty(items=choices(actions[:1]+actions[4:11]+['Block']),name='Interaction')
    before:FloatProperty(name='Takeoff before',default=1.1,min=.1,max=4,subtype='DISTANCE')
    after:FloatProperty(name='Land beyond',default=.85,min=.1,max=4,subtype='DISTANCE')
    side:EnumProperty(name='Contact',items=choices(['Right','Left','Both']))
    info:StringProperty()
class KPD_Take(PropertyGroup):
    rig:PointerProperty(type=bpy.types.Object)
    clip:PointerProperty(type=bpy.types.Action)
    source:PointerProperty(type=bpy.types.Object)
    file:StringProperty()
class KPD_Pin(PropertyGroup):
    kind:EnumProperty(items=choices(['Waypoint','Pose','LeftHand','RightHand','LeftFoot','RightFoot']),name='Type')
    frame:IntProperty(name='Frame',min=0,max=900,default=0,description='Zero spaces waypoints automatically')
    hold:IntProperty(name='Hold frames',min=1,max=120,default=1)
    obj:PointerProperty(type=bpy.types.Object,name='Target')
    facing:BoolProperty(name='Facing',description='Use the yellow arrow as a heading constraint')
    angle:FloatProperty(name='Yaw',subtype='ANGLE',default=0)
    pose:StringProperty()
    active:BoolProperty(name='Enabled',default=True)

def sparse(o):
    return o.control_mode in ('Waypoints','Dance') or (o.control_mode=='Mixed' and o.marker_route)
def marker_list(o):
    return [v for v in o.pins if v.kind=='Waypoint' and v.active]
def markers(o,n):
    points=marker_list(o)
    if len(points)<2:raise ValueError('Place at least two waypoints')
    ans=[]
    for i,v in enumerate(points):
        if not v.obj:raise ValueError('Replace missing waypoint')
        f=v.frame-1 if v.frame else round(i*(n-1)/(len(points)-1))
        if f>=n or (ans and f<=ans[-1][0]):raise ValueError('Waypoint frames must increase within the clip')
        p=v.obj.matrix_world.translation.copy();p.z=o.z+.025
        if ans and (ans[-1][1]-p).length<.02:raise ValueError('Separate consecutive waypoint positions')
        ans.append((f,p,v))
    if ans[0][0]!=0 or ans[-1][0]!=n-1:raise ValueError('Set first and last waypoint frames to 0 for automatic endpoints')
    return ans

def sync_markers(c):
    o=c.scene.kpd
    if not sparse(o):return
    c.view_layer.update()
    vs=marker_list(o)
    if len(vs)<2 or any(not v.obj for v in vs):raise ValueError('Place at least two valid waypoints')
    pts=[v.obj.matrix_world.translation.copy() for v in vs]
    for p in pts:p.z=o.z+.025
    if any((a-b).length<.02 for a,b in zip(pts,pts[1:])):raise ValueError('Separate consecutive waypoints')
    route=o.marker_curve
    if not route or not route.get('kpd_markers') or route.type!='CURVE':
        data=bpy.data.curves.new('Waypoint guide','CURVE');data.dimensions='3D';data.bevel_depth=.008
        route=bpy.data.objects.new('Waypoint guide',data);c.scene.collection.objects.link(route)
        route.hide_render=True;route['kpd_markers']=True;o.marker_curve=route
    if o.route!=route:o.previous_curve=o.route
    o.route=route
    data=route.data
    if data.users>1:data=data.copy();route.data=data
    data.splines.clear()
    sp=data.splines.new('POLY');sp.points.add(len(pts)-1)
    for p,v in zip(sp.points,pts):p.co=(*(route.matrix_world.inverted_safe()@v),1.)
    route.hide_set(False)
    c.view_layer.update()

def marker_times(o,n):
    if not sparse(o):return []
    entries=markers(o,n);dist=0.;anchors=[]
    for j,(f,p,v) in enumerate(entries):
        if j:dist+=(p-entries[j-1][1]).length
        anchors.append((f,dist))
    return anchors

def capture_pose(c,t):
    if not t or t.type!='ARMATURE':raise ValueError('Choose the Mixamo target')
    rig=bones(t);mapping={'Hips':'Hips','Spine':'Spine1','Spine1':'Spine2','Spine2':'Chest','Neck':'Neck1','Head':'Head'}
    for side in ('Right','Left'):
        for a,b in [('Arm','Arm'),('ForeArm','ForeArm'),('Hand','Hand'),('UpLeg','Leg'),('Leg','Shin'),('Foot','Foot'),('ToeBase','ToeBase')]:
            mapping[side+a]=side+b
    if any(x not in rig for x in ('Hips','LeftUpLeg','RightUpLeg','Head','LeftFoot','RightFoot')):raise ValueError('Missing Mixamo pose bones')
    world={dst:t.matrix_world@rig[src].head for src,dst in mapping.items() if src in rig}
    hip=world['Hips'];z=c.scene.kpd.z
    return json.dumps({k:[p.x-hip.x,p.z-z,hip.y-p.y] for k,p in world.items()})

def control_payload(c,pts,moves):
    o=c.scene.kpd;n=len(pts);origin=pts[0]
    payload=dict(sparse=sparse(o),keep=[],heading={},frames={},align=o.pin_finish)
    if sparse(o):
        for f,p,v in markers(o,n):
            payload['keep'].append(f)
            if v.facing:payload['heading'][str(f)]=[math.cos(v.angle),math.sin(v.angle)]
        for m in moves:
            payload['keep'].extend(range(m['start'],m['end']+1))
    if o.control_mode=='Mixed' or o.use_pins:
        for v in o.pins:
            if not v.active or v.kind=='Waypoint':continue
            if not v.frame or v.frame+v.hold-1>n:raise ValueError('Pin outside the generation range')
            for f in range(v.frame-1,v.frame-1+v.hold):
                row=payload['frames'].setdefault(str(f),{})
                if v.kind in row:raise ValueError('Duplicate '+v.kind+' at frame '+str(f+1))
                if v.kind=='Pose':
                    if not v.pose:raise ValueError('Capture a target pose first')
                    row['Pose']=json.loads(v.pose)
                else:
                    if not v.obj:raise ValueError('Missing '+v.kind+' marker')
                    p=v.obj.matrix_world.translation
                    row[v.kind]=[p.x-origin.x,p.z-o.z,origin.y-p.y]
    return payload

def show_controls(l,c,o):
    box=l.box();box.label(text='Precise control',icon='CONSTRAINT_BONE')
    box.prop(o,'control_mode',text='')
    if o.control_mode=='Mixed':box.prop(o,'marker_route')
    else:box.prop(o,'use_pins')
    if sparse(o):
        box.label(text='Shift + RMB to place cursor, then add')
        row=box.row();button(row,'Waypoint','Add waypoint');button(row,'sync','Refresh guide')
        box.label(text='Frame 0 = auto timing | G moves a ring')
        if o.control_mode=='Dance':box.prop(o,'dance')
        button(box,'export','Export root JSON (SOMA / G1)')
    enabled=o.control_mode=='Mixed' or o.use_pins
    if enabled:
        box.label(text='Targets at 3D cursor | G to move')
        for limb in ('Hand','Foot'):
            row=box.row()
            for side in ('Left','Right'):button(row,side+limb,side+' '+limb.lower())
        button(box,'Pose','Capture current Mixamo pose')
    for i,v in enumerate(o.pins):
        if not (sparse(o) if v.kind=='Waypoint' else enabled):continue
        sub=box.box();row=sub.row(align=True);row.prop(v,'active',text='');row.label(text=v.kind);row.prop(v,'frame',text='F')
        button(row,'remove_pin','X',i)
        if v.kind!='Pose':
            r=sub.row();r.prop(v,'obj',text='');button(r,'select_pin','Select',i)
        if v.kind=='Waypoint':
            r=sub.row();r.prop(v,'facing')
            if v.facing:r.prop(v,'angle')
        else:
            sub.prop(v,'hold')
            if v.kind=='Pose':button(sub,'recapture','Replace pose',i)
    if enabled:box.label(text='Pins use generation frames starting at 1')
    if enabled or sparse(o):box.prop(o,'pin_finish')

def pin_op(c,op,i):
    o=c.scene.kpd
    if op=='sync':sync_markers(c)
    elif op=='export':bpy.ops.kpd.export_root('INVOKE_DEFAULT')
    elif op=='select_pin':
        ob=o.pins[i].obj
        if not ob or c.mode!='OBJECT':raise ValueError('Use Object Mode and a valid marker')
        for selected in c.selected_objects:selected.select_set(False)
        ob.select_set(True);c.view_layer.objects.active=ob
    elif op=='remove_pin':
        ob=o.pins[i].obj;o.pins.remove(i)
        if ob and ob.get('kpd_pin') and not any(x.obj==ob for x in o.pins) and ob.users<=1 and not ob.children:
            ob.hide_set(True)
    elif op=='recapture':o.pins[i].pose=capture_pose(c,c.scene.kimodo_bridge.target_armature)
    else:
        pose=capture_pose(c,c.scene.kimodo_bridge.target_armature) if op=='Pose' else ''
        v=o.pins.add();v.kind=op
        if op=='Pose':v.pose=pose
        if op!='Waypoint':v.frame=max(1,c.scene.frame_current)
        if op!='Pose':
            obj=bpy.data.objects.new('KPD '+op,None);c.scene.collection.objects.link(obj)
            obj['kpd_pin']=True;obj.location=c.scene.cursor.location
            obj.show_in_front=True;obj.hide_render=True;obj.show_name=True
            obj.empty_display_size=.14 if op=='Waypoint' else .08
            obj.empty_display_type='CIRCLE' if op=='Waypoint' else 'SPHERE'
            if op=='Waypoint':obj.location.z=o.z+.03
            v.obj=obj
    clear_overlay()

class KPD_ExportRoot(Operator):
    bl_idname='kpd.export_root';bl_label='Export timed XZ waypoints'
    filepath:StringProperty(subtype='FILE_PATH',default='kimodo_waypoints.json')
    check_existing:BoolProperty(default=True,options={'HIDDEN'})
    def invoke(self,c,e):
        c.window_manager.fileselect_add(self);return {'RUNNING_MODAL'}
    def execute(self,c):
        try:
            sync_markers(c);o=c.scene.kpd
            n=timeline(c,samples(o.route,2)[1])[-1][1]
            vs=markers(o,n);start=vs[0][1]
            result=[]
            for facing in (False,True):
                group=[v for v in vs if v[2].facing==facing]
                if not group:continue
                entry=dict(type='root2d',frame_indices=[f for f,p,v in group],smooth_root_2d=[[p.x-start.x,start.y-p.y] for f,p,v in group])
                if facing:entry['global_root_heading']=[[math.cos(v.angle),math.sin(v.angle)] for f,p,v in group]
                result.append(entry)
            Path(bpy.path.abspath(self.filepath)).write_text(json.dumps(result,indent=2),encoding='utf8')
        except Exception as ex:self.report({'ERROR'},str(ex));return {'CANCELLED'}
        return {'FINISHED'}

def switch_route(o,c):
    if not sparse(o) and o.marker_curve and o.route==o.marker_curve:
        o.marker_curve.hide_set(True);o.route=o.previous_curve
    clear_overlay()
class KPD_Settings(PropertyGroup):
    control_mode:EnumProperty(name='Control mode',items=[('Dense','Dense Path','Follow every sampled point'),('Waypoints','Waypoints (SOMA)','Sparse frame targets'),('Dance','Dancing Waypoints','Dance between markers'),('Mixed','Mixed Constraints','Combine root, hand, foot and pose keys')],update=switch_route)
    marker_route:BoolProperty(name='Use waypoints instead of drawn path',default=True,update=switch_route)
    marker_curve:PointerProperty(type=bpy.types.Object)
    previous_curve:PointerProperty(type=bpy.types.Object)
    pin_finish:BoolProperty(name='Refine contact after retarget',default=True)
    use_pins:BoolProperty(name='Pose and limb targets')
    dance:StringProperty(name='Dance prompt',default='A person dances between the waypoints with rhythmic steps and natural weight shifts')
    pins:CollectionProperty(type=KPD_Pin)
    sections:CollectionProperty(type=KPD_Section)
    events:CollectionProperty(type=KPD_Event)
    takes:CollectionProperty(type=KPD_Take)
    timeline:BoolProperty(name='Use section timing')
    corners:FloatProperty(name='Corner rounding',default=0,min=0,max=.8,subtype='DISTANCE')
    floor_mesh:PointerProperty(name='Ground mesh',type=bpy.types.Object,poll=lambda self,obj:obj.type=='MESH')
    width:FloatProperty(name='Body radius',default=.3,min=.08,max=1)
    height:FloatProperty(name='Body height',default=1.8,min=.6,max=3)
    style:EnumProperty(name='Take',items=choices(['Natural','Athletic','Cinematic','All three']))
    seed:IntProperty(name='Seed',default=7,min=0,max=999999)
    stabilize:FloatProperty(name='Spine / pelvis smoothing',default=.2,min=0,max=.8)
    plant:BoolProperty(name='Foot planting',default=True)
    vault_v12:BoolProperty(name='v1.2 vault clearance and wrist hold',default=True,description='Adds early leg tuck and wrist targets before generation for SOMA-RP v1.2')
    palms:BoolProperty(name='Vault / climb hand reach',default=True)
    obstacle_ui:BoolProperty(name='Interactions')
    take_ui:BoolProperty(name='Takes and cleanup',default=True)
    boundary:FloatProperty(name='Split at %',min=.1,max=99.9,default=50)

    tolerance:FloatProperty(name="Stroke cleanup",default=.05,min=0,max=.3,subtype='DISTANCE',description="Maximum sideways deviation to simplify. Zero keeps raw samples")
    snap:BoolProperty(name="Snap to obstacles",default=True)
    radius:FloatProperty(name="Snap distance",default=.25,min=.01,max=3,subtype='DISTANCE')
    falloff:FloatProperty(name="Edit reach",default=.85,min=.15,max=5,subtype='DISTANCE')
    route:PointerProperty(type=bpy.types.Object,poll=curve_only,name="Path")
    seconds:FloatProperty(name="Seconds",min=2,max=30,default=5,precision=2)
    z:FloatProperty(name="Floor Z",default=.02219,subtype='DISTANCE')
    avoid:BoolProperty(name="Over obstacles",default=True)
    clearance:FloatProperty(name="Top clearance",default=.12,min=.03,max=3,subtype='DISTANCE')
    margin:FloatProperty(name="Edge buffer",default=.15,min=.02,max=2,subtype='DISTANCE')
    ramp:FloatProperty(name="Ramp length",default=.85,min=.15,max=5,subtype='DISTANCE')
    reverse:BoolProperty(name="Reverse direction")
    message:StringProperty(default="Draw a stroke or choose an open curve")

import numpy as np
from mathutils.geometry import convex_hull_2d

def terrain(opt,points):
    obj=opt.floor_mesh
    if not obj:return np.full(len(points),opt.z)
    ev=obj.evaluated_get(bpy.context.evaluated_depsgraph_get())
    inv=ev.matrix_world.inverted_safe()
    start=max((ev.matrix_world@Vector(v)).z for v in ev.bound_box)+1
    down=inv.to_3x3()@Vector((0,0,-1))
    out=[]
    for p in points:
        hit,loc,_,_=ev.ray_cast(inv@Vector((p[0],p[1],start)),down)
        out.append((ev.matrix_world@loc).z if hit else opt.z)
    return np.array(out)

def obstacles(c):
    dg=c.evaluated_depsgraph_get()
    floor=c.scene.kpd.z
    boxes=[]
    for obj in c.visible_objects:
        if obj==c.scene.kpd.floor_mesh or obj.type!='MESH' or obj.find_armature() or obj.get('kpd_ignore'):continue
        ev=obj.evaluated_get(dg)
        corners=[ev.matrix_world@Vector(v) for v in ev.bound_box]
        top=max(p.z for p in corners)
        if top<=floor+.005:continue
        flat=[p.to_2d() for p in corners]
        hull=np.array([tuple(flat[i]) for i in convex_hull_2d(flat)])
        if len(hull)<3:continue
        edges=np.roll(hull,-1,axis=0)-hull
        normals=np.stack([edges[:,1],-edges[:,0]],axis=1)
        normals/=np.maximum(np.linalg.norm(normals,axis=1,keepdims=True),1e-10)
        if np.sum((hull-hull.mean(0))*normals)<0:normals*=-1
        boxes.append((normals.T,np.sum(normals*hull,axis=1),top,obj.name))
    return boxes

def profile(pts,opt,boxes):
    xy=np.asarray([(p.x,p.y) for p in pts])
    base=terrain(opt,pts)+.025;heights=base.copy()
    hits=[]
    for normal,offset,top,name in boxes:
        obj=bpy.context.scene.objects.get(name)
        if obj and min((obj.matrix_world@Vector(v)).z for v in obj.bound_box)>opt.z+.85:continue
        outside=(xy@normal-offset).max(axis=1)
        contact=np.flatnonzero(outside<=.018)
        if not len(contact):continue
        # Distance along the stroke prevents a nearby parallel pass from rising.
        arc=np.r_[0.,np.cumsum(np.linalg.norm(np.diff(xy,axis=0),axis=1))]
        at=arc[contact]
        j=np.searchsorted(at,arc)
        outside=np.minimum(abs(arc-at[np.maximum(j-1,0)]),abs(arc-at[np.minimum(j,len(at)-1)]))
        hits.append(name)
        u=np.clip((outside-opt.margin-.04)/opt.ramp,0,1)
        weight=1-u*u*(3-2*u)
        heights=np.maximum(heights,base+(top+opt.clearance-base)*weight)
    return [Vector((p.x,p.y,float(z))) for p,z in zip(pts,heights)],hits

def dense(pts):
    out=[]
    for a,b in zip(pts,pts[1:]):
        n=max(1,math.ceil((a-b).to_2d().length/.035))
        out.extend(a.lerp(b,j/n) for j in range(n))
    return out+[pts[-1]]

def fit(c,o):
    opt=c.scene.kpd
    _,length=samples(o,2)
    pts,_=samples(o,max(3,math.ceil(length/.032)+1))
    coords,hits=profile(pts,opt,obstacles(c))
    data=o.data
    data.splines.clear()
    sp=data.splines.new('POLY');sp.points.add(len(coords)-1)
    for p,v in zip(sp.points,coords):p.co=(*(o.matrix_world.inverted_safe()@v),1)
    o.show_in_front=False
    o['kpd_fitted']=True
    opt.message=f'{len(hits)} obstacles | {length:.2f} m'
    return hits

class KPD_Refit(Operator):
    bl_idname='kpd.refit';bl_label='Fit Path Over Obstacles';bl_options={'REGISTER','UNDO'}
    def execute(self,c):
        opt=c.scene.kpd;o=opt.route
        try:
            if not o:raise ValueError('Choose a path')
            samples(o,2)
            if not o.get('kpd_fitted') or o.data.users>1:
                new=o.copy();new.data=o.data.copy();c.scene.collection.objects.link(new)
                new.name='Kimodo Overpass';new.hide_render=True
                if o.name.startswith('Kimodo Route'):o.hide_set(True)
                opt.route=new;o=new
                c.view_layer.update()
            fit(c,o)
        except ValueError as exc:self.report({'ERROR'},str(exc));return {'CANCELLED'}
        return {'FINISHED'}

def samples(o,count,reverse=False,xyz=False):
    if not o or len(o.data.splines)!=1:raise ValueError("Choose one continuous path")
    sp=o.data.splines[0]
    if sp.use_cyclic_u:raise ValueError("Use an open path")
    pts=[]
    if sp.type=='BEZIER':
        b=sp.bezier_points
        for i in range(len(b)-1):
            pts.extend(interpolate_bezier(b[i].co,b[i].handle_right,b[i+1].handle_left,b[i+1].co,25)[:-1])
        pts.append(b[-1].co)
    elif sp.type=='POLY':pts=[p.co.xyz for p in sp.points]
    else:raise ValueError("Use a Bezier or Poly curve")
    pts=[o.matrix_world@p for p in pts]
    if reverse:pts.reverse()
    dist=[0.]
    for a,b in zip(pts,pts[1:]):dist.append(dist[-1]+(a-b).to_2d().length)
    if dist[-1]<.15:raise ValueError("Draw a longer path")
    out=[]
    for i in range(count):
        x=dist[-1]*i/(count-1)
        j=min(len(pts)-2,bisect.bisect_right(dist,x)-1)
        out.append(pts[j].lerp(pts[j+1],(x-dist[j])/max(1e-9,dist[j+1]-dist[j])))
    return (out if xyz else [p.to_2d() for p in out]),dist[-1]

def create_curve(context,pts):
    data=bpy.data.curves.new("Kimodo Route",'CURVE')
    data.dimensions='3D';data.resolution_u=16;data.bevel_depth=.016;data.bevel_resolution=2
    sp=data.splines.new('POLY');sp.points.add(len(pts)-1)
    for b,p in zip(sp.points,pts):b.co=(*p,1)
    o=bpy.data.objects.new("Kimodo Route",data);context.scene.collection.objects.link(o)
    o.hide_render=True;o.show_in_front=True;o.color=(1,.08,.015,1)
    mat=bpy.data.materials.get('Kimodo Route Orange') or bpy.data.materials.new('Kimodo Route Orange')
    mat.diffuse_color=o.color;data.materials.append(mat)
    clear_overlay()
    context.scene.kpd.route=o
    context.view_layer.update()
    if context.scene.kpd.avoid:o['kpd_fitted']=True;o.show_in_front=False
    return o

def snap_xy(p,boxes,radius):
    best=(radius,None,None)
    for normals,offset,top,name in boxes:
        q=np.array(tuple(p),dtype=float)
        for _ in range(12):
            d=q@normals-offset
            i=int(d.argmax())
            if d[i]<=1e-7:break
            q-=normals[:,i]*d[i]
        distance=(Vector(q)-p).length
        if distance>best[0]:continue
        if distance>1e-6:
            for _ in range(8):
                d=q@normals-offset+.035
                i=int(d.argmax())
                if d[i]<=1e-7:break
                q-=normals[:,i]*d[i]
        best=(distance,Vector(q),name)
    return (best[1],best[2]) if best[2] else (p,None)

def move_section(base,index,target,width,opt,boxes):
    delta=target-base[index].to_2d()
    pts=list(base)
    for j in range(max(0,index-width),min(len(base),index+width+1)):
        w=.5+.5*math.cos(math.pi*(j-index)/width)
        pts[j]=base[j]+delta.to_3d()*w
    return profile(pts,opt,boxes)[0] if opt.avoid else pts

def save_edit(c,line):
    opt=c.scene.kpd
    pts=dense(line)
    if opt.avoid:pts,_=profile(pts,opt,obstacles(c))
    data=bpy.data.curves.new('Kimodo Edited','CURVE')
    data.dimensions='3D';data.bevel_depth=.016;data.bevel_resolution=2
    sp=data.splines.new('POLY');sp.points.add(len(pts)-1)
    for p,v in zip(sp.points,pts):p.co=(*v,1)
    o=bpy.data.objects.new('Kimodo Edited',data)
    c.scene.collection.objects.link(o)
    o.hide_render=True;o.color=(1,.08,.015,1)
    mat=bpy.data.materials.get('Kimodo Route Orange')
    if mat:data.materials.append(mat)
    o['kpd_fitted']=opt.avoid
    clear_overlay()
    opt.route=o
    opt.message='Edited path ready. Scan before generating.'
    return o

class KPD_Edit(Operator):
    bl_idname='kpd.edit';bl_label='Edit Path';bl_options={'UNDO','BLOCKING'}
    def invoke(self,c,e):
        opt=c.scene.kpd
        self.src=opt.route
        try:_,length=samples(self.src,2)
        except ValueError as exc:self.report({'WARNING'},str(exc));return {'CANCELLED'}
        self.line,_=samples(self.src,max(4,math.ceil(length/.03)+1),False,True)
        self.ids=np.linspace(0,len(self.line)-1,max(3,round(length/.38)+1),dtype=int).tolist()
        self.boxes=obstacles(c) if opt.avoid else []
        self.area=c.area;self.region=next(r for r in c.area.regions if r.type=='WINDOW')
        self.rv=c.space_data.region_3d
        self.index=None;self.changed=False;self.hidden=self.src.hide_get()
        self.src.hide_set(True)
        self.handle=bpy.types.SpaceView3D.draw_handler_add(self.preview,(),'WINDOW','POST_VIEW')
        self.hint()
        c.window_manager.modal_handler_add(self);self.area.tag_redraw()
        return {'RUNNING_MODAL'}
    def hint(self,name=None):
        self.area.header_text_set(('Snapped to '+name+'  |  ' if name else '')+'Drag dots in XY  |  Ctrl bypasses snap  |  Enter saves copy  |  Esc cancels')
    def preview(self):
        if bpy.context.area!=self.area:return
        import gpu
        from gpu_extras.batch import batch_for_shader
        sh=gpu.shader.from_builtin('UNIFORM_COLOR');sh.bind()
        sh.uniform_float('color',(1,.25,.02,1))
        batch_for_shader(sh,'LINE_STRIP',{'pos':self.line}).draw(sh)
        gpu.state.point_size_set(9)
        try:
            sh.uniform_float('color',(.05,.85,1,1))
            batch_for_shader(sh,'POINTS',{'pos':[self.line[i] for i in self.ids]}).draw(sh)
            if self.index is not None:
                sh.uniform_float('color',(1,1,.05,1))
                batch_for_shader(sh,'POINTS',{'pos':[self.line[self.index]]}).draw(sh)
        finally:gpu.state.point_size_set(1)
    def close(self):
        bpy.types.SpaceView3D.draw_handler_remove(self.handle,'WINDOW')
        self.area.header_text_set(None);self.area.tag_redraw()
    def cancel(self,c):
        self.src.hide_set(self.hidden);self.close()
    def plane(self,mouse):
        a=vu.region_2d_to_origin_3d(self.region,self.rv,mouse)
        v=vu.region_2d_to_vector_3d(self.region,self.rv,mouse)
        if abs(v.z)<.04:return None
        return intersect_line_plane(a,a+v,self.base[self.index],Vector((0,0,1)))
    def modal(self,c,e):
        try:return self.step(c,e)
        except Exception as exc:
            self.cancel(c);self.report({'ERROR'},str(exc));return {'CANCELLED'}
    def step(self,c,e):
        opt=c.scene.kpd
        if e.type in {'ESC','RIGHTMOUSE'}:self.cancel(c);return {'CANCELLED'}
        if e.type in {'RET','NUMPAD_ENTER'} and e.value=='PRESS':
            if not self.changed:self.cancel(c);return {'CANCELLED'}
            save_edit(c,self.line);self.close();return {'FINISHED'}
        if e.type in {'MIDDLEMOUSE','WHEELUPMOUSE','WHEELDOWNMOUSE'}:return {'PASS_THROUGH'}
        mouse=Vector((e.mouse_x-self.region.x,e.mouse_y-self.region.y))
        if e.type=='LEFTMOUSE' and e.value=='PRESS':
            self.index=None;limit=16*c.preferences.system.ui_scale
            for i in self.ids:
                q=vu.location_3d_to_region_2d(self.region,self.rv,self.line[i])
                if q is not None and (q-mouse).length<limit:
                    self.index=i;limit=(q-mouse).length
            if self.index is not None:
                self.base=self.line;self.start=self.plane(mouse)
                if self.start is None:
                    self.index=None;self.report({'WARNING'},'Use a higher viewing angle')
        elif e.type=='LEFTMOUSE' and e.value=='RELEASE':
            self.index=None;self.hint()
        elif self.index is not None and e.type in {'MOUSEMOVE','LEFT_CTRL','RIGHT_CTRL'}:
            pt=self.plane(mouse)
            if pt is not None and (pt-self.start).length<100:
                target=(self.base[self.index]+(pt-self.start)).to_2d()
                name=None
                if opt.snap and not e.ctrl:target,name=snap_xy(target,self.boxes,opt.radius)
                self.line=move_section(self.base,self.index,target,round(opt.falloff/.03),opt,self.boxes)
                self.changed=True;self.hint(name)
        self.area.tag_redraw()
        return {'RUNNING_MODAL'}

def stroke_line(raw,opt,boxes):
    # Simplify against finite segments so reversals survive.
    pts=raw
    if opt.tolerance and len(raw)>2:
        keep={0,len(raw)-1}
        stack=[(0,len(raw)-1)]
        while stack:
            i,j=stack.pop()
            ab=raw[j]-raw[i]
            denom=max(ab.length_squared,1e-12)
            limit=opt.tolerance**2
            split=None
            for k in range(i+1,j):
                v=raw[k]-raw[i]
                err=(v-ab*min(1,max(0,v.dot(ab)/denom))).length_squared
                if err>limit:limit=err;split=k
            if split is not None:
                keep.add(split)
                stack.extend(((i,split),(split,j)))
        pts=[raw[i] for i in sorted(keep)]
    if opt.corners and len(pts)>2:
        rounded=[pts[0]]
        for a,b,d in zip(pts,pts[1:],pts[2:]):
            r=min(opt.corners,.45*(a-b).length,.45*(d-b).length)
            u=b+(a-b).normalized()*r;v=b+(d-b).normalized()*r
            for t in (0,.2,.4,.6,.8,1):rounded.append(u.lerp(b,t).lerp(b.lerp(v,t),t))
        pts=rounded+[pts[-1]]
    return profile(dense(pts),opt,boxes)[0] if opt.avoid else pts

class KPD_Draw(Operator):
    bl_idname='kpd.draw';bl_label='Draw Path';bl_options={'REGISTER','UNDO'}
    def invoke(self,c,e):
        self.area=c.area;self.region=next(r for r in c.area.regions if r.type=='WINDOW')
        self.rv=c.space_data.region_3d;self.pts=[];self.drag=False;self.line=[];self.boxes=obstacles(c) if c.scene.kpd.avoid else []
        self.handle=bpy.types.SpaceView3D.draw_handler_add(self.preview,(), 'WINDOW','POST_VIEW')
        self.area.header_text_set("Drag freely in any direction  |  Release to finish  |  Esc cancels")
        c.window.cursor_modal_set('CROSSHAIR');c.window_manager.modal_handler_add(self);return {'RUNNING_MODAL'}
    def preview(self):
        if len(self.pts)<2 or bpy.context.area!=self.area:return
        import gpu
        from gpu_extras.batch import batch_for_shader
        sh=gpu.shader.from_builtin('UNIFORM_COLOR');sh.bind();sh.uniform_float('color',(1,.09,.015,1))
        batch_for_shader(sh,'LINE_STRIP',{'pos':self.line}).draw(sh)
    def cancel(self,c):
        bpy.types.SpaceView3D.draw_handler_remove(self.handle,'WINDOW')
        self.area.header_text_set(None);c.window.cursor_modal_restore();self.area.tag_redraw()
    def modal(self,c,e):
        if e.type in {'ESC','RIGHTMOUSE'}:self.cancel(c);return {'CANCELLED'}
        r=self.region;x=e.mouse_x-r.x;y=e.mouse_y-r.y
        inside=0<=x<r.width and 0<=y<r.height
        if e.type=='LEFTMOUSE' and e.value=='PRESS' and inside:self.drag=True
        if self.drag and inside and e.type in {'LEFTMOUSE','MOUSEMOVE'}:
            a=vu.region_2d_to_origin_3d(r,self.rv,(x,y));v=vu.region_2d_to_vector_3d(r,self.rv,(x,y))
            pt=intersect_line_plane(a,a+v,Vector((0,0,c.scene.kpd.z+.02)),Vector((0,0,1)))
            if pt is not None and (pt-a).dot(v)>0 and (not self.pts or (pt-self.pts[-1]).length>(.001 if e.value=='RELEASE' else .025)):
                if self.pts and (pt-self.pts[0]).length>200:
                    self.report({'WARNING'},'Draw from above, away from the horizon')
                    self.cancel(c);return {'CANCELLED'}
                self.pts.append(pt)
                self.line=stroke_line(self.pts,c.scene.kpd,self.boxes)
                self.area.tag_redraw()
        if e.type=='LEFTMOUSE' and e.value=='RELEASE' and self.drag:
            self.cancel(c)
            if len(self.pts)<2 or sum((a-b).length for a,b in zip(self.pts,self.pts[1:]))<.16:self.report({'WARNING'},"Draw a longer stroke from above");return {'CANCELLED'}
            create_curve(c,self.line);return {'FINISHED'}
        return {'RUNNING_MODAL'}

# Five SOMA poses from the tested jump, normalized to the direction of travel.
REFERENCE = [[-12, [[0.029226, -0.013444, -0.482009], [0.132416, -0.060305, 0.10346], [-0.025946, -0.1204, 0.01709], [0.179153, -0.191419, 0.097837], [-0.017615, 0.002552, 0.18671], [-0.052865, 0.110758, 0.046558], [-0.052345, 0.179041, 0.037359], [0.0, -0.0, 1e-06], [-0.002172, 0.004533, -0.000285], [-0.186129, -0.061574, 0.006023], [-0.186757, 0.070559, -0.005397], [0.149298, -0.411657, 0.448864], [-0.815092, -0.472633, -0.006889], [0.122184, -1.328522, 0.046629], [-0.153595, -0.243835, 0.586261], [0.021056, 0.171332, -0.103462], [0.123918, -0.018186, -0.190242], [0.0, 0.153149, 0.0], [0.138965, 0.273481, -0.285435], [-0.043048, 0.0443, -0.03122], [0.08764, 0.074259, -0.180487], [0.0, -0.0, -0.3661], [-0.054073, 0.053901, -0.368947], [-0.0, -0.0, 0.0], [-0.012558, 0.039262, -0.023525], [0.053797, 0.000313, -0.372543], [0.0, -0.0, -0.241225], [-0.015345, -0.00123, -0.416933], [0.010289, 0.05512, -1.06021], [0.014617, 0.029278, -0.005344], [0.022785, -0.001198, -0.248162], [0.014877, -0.009908, -0.597054], [0.023894, 0.012961, -0.349802], [0.0, 0.0, -0.0], [0.009166, 0.01349, -0.060105], [0.04432, -0.062184, -0.276417], [0.0, -0.0, -0.110633], [-0.074806, 0.076633, -0.313287], [-0.0, 0.0, -0.0], [0.29855, 0.010261, -0.172261], [0.170536, -0.37319, 0.712026], [-0.025573, 1.706087, 0.046147], [-0.276431, 0.567422, -0.699025], [-0.053662, -0.092768, 0.036574], [0.122511, 0.00079, 0.249848], [-0.0, -0.221493, 0.0], [0.084325, -0.302233, 0.297874], [-0.049731, -0.034858, 0.028205], [0.090076, -0.06911, 0.085599], [-0.0, 0.0, 0.192344], [-0.042941, -0.070227, 0.209592], [0.0, 0.0, -0.0], [-0.025763, -0.033951, 0.022106], [0.065812, 0.018559, 0.257876], [-0.112735, -0.037718, 0.246926], [-0.011633, 0.000549, 0.342652], [-0.078379, -0.047353, 0.97075], [-0.000476, -0.026376, 0.006154], [0.028651, 0.070756, 0.351484], [-0.0, 0.0, 0.327899], [0.025112, -0.006061, 0.187743], [0.0, 0.0, 0.0], [-0.010275, 0.005049, 0.057165], [0.000237, 0.211386, 0.369544], [-0.0, -0.0, 0.14247], [-0.07481, -0.079527, 0.317948], [-0.0, 0.0, 0.0], [0.044844, 0.030658, 0.40142], [0.196861, -0.015618, -0.000777], [0.218803, -0.031907, 0.114123], [-0.306771, -0.019757, 0.025959], [0.0, -0.0, 0.0], [-1.599005, -0.140672, 0.126106], [1.83963, 0.004819, -0.010969], [-0.491311, -0.154117, -0.068618], [-0.098119, 0.018752, -0.022943], [-0.0, -0.0, 0.0]], 1.0920417547225951], [-5, [[-0.100948, 0.011747, -0.262754], [0.331378, -0.005338, 0.05467], [0.04282, -0.038361, 0.017316], [0.299393, -0.083738, 0.044801], [-0.066083, 0.002004, 0.210504], [-0.066854, 0.053865, -0.009725], [-0.165253, 0.040537, -0.001812], [0.0, -0.0, 1e-06], [-0.00401, -0.001394, 0.00071], [-0.189239, -0.06641, 0.00529], [-0.190043, 0.063809, -0.003947], [0.225414, -0.295421, 0.075718], [-0.409414, -0.055068, -0.377268], [0.002692, -0.667333, 0.025523], [-0.127003, -0.395835, 0.425754], [0.021056, 0.171332, -0.103462], [0.123918, -0.018186, -0.190242], [0.0, 0.153149, 0.0], [0.156121, 0.286168, -0.303738], [-0.043048, 0.0443, -0.03122], [0.08764, 0.074259, -0.180487], [0.0, -0.0, -0.3661], [-0.054073, 0.053901, -0.368947], [-0.0, -0.0, 0.0], [-0.012558, 0.039262, -0.023525], [0.053797, 0.000313, -0.372543], [0.0, -0.0, -0.241225], [-0.015345, -0.00123, -0.416933], [0.01418, 0.042705, -1.082019], [0.014617, 0.029278, -0.005344], [0.022785, -0.001198, -0.248162], [0.014877, -0.009908, -0.597054], [0.023894, 0.012961, -0.349802], [0.0, 0.0, -0.0], [0.009166, 0.01349, -0.060105], [0.04432, -0.062184, -0.276417], [0.0, -0.0, -0.110633], [-0.074806, 0.076633, -0.313287], [-0.0, 0.0, -0.0], [0.267735, 0.223018, 0.096418], [-0.690154, -0.287867, 0.077087], [0.03956, 1.17127, -0.068607], [-0.123312, -0.011081, -0.654338], [-0.053662, -0.092768, 0.036574], [0.122511, 0.00079, 0.249848], [-0.0, -0.221493, 0.0], [0.092149, -0.272737, 0.266518], [-0.049731, -0.034858, 0.028205], [0.090076, -0.06911, 0.085599], [-0.0, 0.0, 0.192344], [-0.042941, -0.070227, 0.209592], [0.0, 0.0, -0.0], [-0.025763, -0.033951, 0.022106], [0.065812, 0.018559, 0.257876], [-0.112735, -0.037718, 0.246926], [-0.011633, 0.000549, 0.342652], [-0.079375, -0.047238, 0.86774], [-0.000476, -0.026376, 0.006154], [0.028651, 0.070756, 0.351484], [-0.0, 0.0, 0.327899], [0.025112, -0.006061, 0.187743], [0.0, 0.0, 0.0], [-0.010275, 0.005049, 0.057165], [0.000237, 0.211386, 0.369544], [-0.0, -0.0, 0.14247], [-0.07481, -0.079527, 0.317948], [-0.0, 0.0, 0.0], [-0.990385, 0.355988, 0.09234], [2.4704, 0.000102, -0.02586], [-0.11737, -0.214921, -0.071456], [-0.021134, -0.020857, 0.015146], [0.0, -0.0, 0.0], [-1.699553, -0.070072, 0.16883], [1.634325, 0.0063, 0.009604], [-0.382258, -0.080598, -0.093502], [-0.081335, 0.019283, -0.02319], [-0.0, -0.0, 0.0]], 0.5035843253144874], [0, [[-0.129221, 0.018557, -0.240865], [0.341008, -0.007025, 0.041298], [0.051661, -0.039594, 0.007071], [0.325588, -0.081466, 0.025343], [-0.048871, -0.002649, 0.236105], [-0.065769, 0.047346, -0.013934], [-0.176879, 0.024437, 0.006283], [0.0, -0.0, 1e-06], [-0.003642, -0.000987, 0.000661], [-0.188466, -0.065709, 0.004778], [-0.189205, 0.063939, -0.003472], [0.256279, -0.290493, 0.047223], [-0.363858, -0.0498, -0.431122], [0.008385, -0.589342, 0.013666], [-0.109878, -0.440854, 0.45926], [0.021056, 0.171332, -0.103462], [0.123918, -0.018186, -0.190242], [0.0, 0.153149, 0.0], [0.159795, 0.29248, -0.305646], [-0.043048, 0.0443, -0.03122], [0.08764, 0.074259, -0.180487], [0.0, -0.0, -0.3661], [-0.054073, 0.053901, -0.368947], [-0.0, -0.0, 0.0], [-0.012558, 0.039262, -0.023525], [0.053797, 0.000313, -0.372543], [0.0, -0.0, -0.241225], [-0.015345, -0.00123, -0.416933], [0.015105, 0.043175, -1.091676], [0.014617, 0.029278, -0.005344], [0.022785, -0.001198, -0.248162], [0.014877, -0.009908, -0.597054], [0.023894, 0.012961, -0.349802], [0.0, 0.0, -0.0], [0.009166, 0.01349, -0.060105], [0.04432, -0.062184, -0.276417], [0.0, -0.0, -0.110633], [-0.074806, 0.076633, -0.313287], [-0.0, 0.0, -0.0], [0.303794, 0.19269, 0.142262], [-0.689258, -0.294621, 0.125752], [0.045052, 1.239444, -0.086816], [-0.121417, -0.017709, -0.69427], [-0.053662, -0.092768, 0.036574], [0.122511, 0.00079, 0.249848], [-0.0, -0.221493, 0.0], [0.094072, -0.276856, 0.269879], [-0.049731, -0.034858, 0.028205], [0.090076, -0.06911, 0.085599], [-0.0, 0.0, 0.192344], [-0.042941, -0.070227, 0.209592], [0.0, 0.0, -0.0], [-0.025763, -0.033951, 0.022106], [0.065812, 0.018559, 0.257876], [-0.112735, -0.037718, 0.246926], [-0.011633, 0.000549, 0.342652], [-0.080263, -0.046907, 0.873413], [-0.000476, -0.026376, 0.006154], [0.028651, 0.070756, 0.351484], [-0.0, 0.0, 0.327899], [0.025112, -0.006061, 0.187743], [0.0, 0.0, 0.0], [-0.010275, 0.005049, 0.057165], [0.000237, 0.211386, 0.369544], [-0.0, -0.0, 0.14247], [-0.07481, -0.079527, 0.317948], [-0.0, 0.0, 0.0], [-1.196553, 0.395384, 0.059647], [2.524726, 0.014379, -0.032247], [-0.181539, -0.192893, -0.099608], [-0.024235, -0.018208, 0.019223], [0.0, -0.0, 0.0], [-1.612647, -0.095318, 0.15005], [1.609773, 0.002502, 0.006875], [-0.324192, -0.115887, -0.088417], [-0.078372, 0.017686, -0.024247], [-0.0, -0.0, 0.0]], 0.4723372459420814], [5, [[-0.179873, 0.015912, -0.209146], [0.342242, -0.002629, 0.023315], [0.05153, -0.029795, -0.006299], [0.345208, -0.075004, -0.002726], [-0.011084, -0.014177, 0.253701], [-0.062474, 0.055822, -0.015783], [-0.183426, -0.005732, 0.029269], [0.0, -0.0, 1e-06], [-0.002611, 0.001428, 0.000459], [-0.187778, -0.063265, 0.005348], [-0.188823, 0.066432, -0.003968], [0.282753, -0.237511, 0.024701], [-0.252661, -0.036134, -0.56255], [0.016883, -0.464749, -0.00382], [-0.057688, -0.454356, 0.49371], [0.021056, 0.171332, -0.103462], [0.123918, -0.018186, -0.190242], [0.0, 0.153149, 0.0], [0.156554, 0.296459, -0.303587], [-0.043048, 0.0443, -0.03122], [0.08764, 0.074259, -0.180487], [0.0, -0.0, -0.3661], [-0.054073, 0.053901, -0.368947], [-0.0, -0.0, 0.0], [-0.012558, 0.039262, -0.023525], [0.053797, 0.000313, -0.372543], [0.0, -0.0, -0.241225], [-0.015345, -0.00123, -0.416933], [0.017482, 0.046695, -1.092424], [0.014617, 0.029278, -0.005344], [0.022785, -0.001198, -0.248162], [0.014877, -0.009908, -0.597054], [0.023894, 0.012961, -0.349802], [0.0, 0.0, -0.0], [0.009166, 0.01349, -0.060105], [0.04432, -0.062184, -0.276417], [0.0, -0.0, -0.110633], [-0.074806, 0.076633, -0.313287], [-0.0, 0.0, -0.0], [0.371408, 0.145881, 0.161258], [-0.535291, -0.279511, 0.309846], [0.059862, 1.263459, -0.121353], [-0.159363, -0.043305, -0.753044], [-0.053662, -0.092768, 0.036574], [0.122511, 0.00079, 0.249848], [-0.0, -0.221493, 0.0], [0.098555, -0.286756, 0.275848], [-0.049731, -0.034858, 0.028205], [0.090076, -0.06911, 0.085599], [-0.0, 0.0, 0.192344], [-0.042941, -0.070227, 0.209592], [0.0, 0.0, -0.0], [-0.025763, -0.033951, 0.022106], [0.065812, 0.018559, 0.257876], [-0.112735, -0.037718, 0.246926], [-0.011633, 0.000549, 0.342652], [-0.083117, -0.048775, 0.872044], [-0.000476, -0.026376, 0.006154], [0.028651, 0.070756, 0.351484], [-0.0, 0.0, 0.327899], [0.025112, -0.006061, 0.187743], [0.0, 0.0, 0.0], [-0.010275, 0.005049, 0.057165], [0.000237, 0.211386, 0.369544], [-0.0, -0.0, 0.14247], [-0.07481, -0.079527, 0.317948], [-0.0, 0.0, 0.0], [-1.511209, 0.400064, 0.044927], [2.273967, 0.025457, -0.015758], [-0.097745, -0.064881, -0.141029], [-0.023569, -0.026656, 0.030115], [0.0, -0.0, 0.0], [-1.480367, -0.160667, 0.111976], [1.60726, -0.000398, 0.0094], [-0.291538, -0.168525, -0.017238], [-0.056135, 0.018688, -0.025323], [-0.0, -0.0, 0.0]], 0.4908457994470252], [12, [[-0.346695, 0.006255, -0.022158], [0.170879, 0.001469, 0.0571], [-0.037905, 0.012332, 0.016312], [0.278843, -0.035993, 0.057557], [0.310562, 0.08313, -0.042755], [-0.066704, 0.026352, -0.001942], [-0.208275, 0.040179, -0.011906], [0.0, -0.0, 1e-06], [-4e-06, 0.00203, 0.000322], [-0.183289, -0.063396, 0.005724], [-0.182499, 0.067601, -0.004678], [0.388895, 0.107526, 0.089563], [0.201986, 0.403719, -0.880148], [0.006348, -0.800339, -0.031059], [-0.358928, -0.484967, 0.350454], [0.021056, 0.171332, -0.103462], [0.123918, -0.018186, -0.190242], [0.0, 0.153149, 0.0], [0.181559, 0.303089, -0.281953], [-0.043048, 0.0443, -0.03122], [0.08764, 0.074259, -0.180487], [0.0, -0.0, -0.3661], [-0.054073, 0.053901, -0.368947], [-0.0, -0.0, 0.0], [-0.012558, 0.039262, -0.023525], [0.053797, 0.000313, -0.372543], [0.0, -0.0, -0.241225], [-0.015345, -0.00123, -0.416933], [0.032567, 0.033009, -1.094427], [0.014617, 0.029278, -0.005344], [0.022785, -0.001198, -0.248162], [0.014877, -0.009908, -0.597054], [0.023894, 0.012961, -0.349802], [0.0, 0.0, -0.0], [0.009166, 0.01349, -0.060105], [0.04432, -0.062184, -0.276417], [0.0, -0.0, -0.110633], [-0.074806, 0.076633, -0.313287], [-0.0, 0.0, -0.0], [0.489129, -0.027383, 0.172681], [-0.042938, -0.297008, 0.907921], [0.014325, 1.372983, 0.033118], [-0.115379, 0.372759, -0.851902], [-0.053662, -0.092768, 0.036574], [0.122511, 0.00079, 0.249848], [-0.0, -0.221493, 0.0], [0.082958, -0.307833, 0.298903], [-0.049731, -0.034858, 0.028205], [0.090076, -0.06911, 0.085599], [-0.0, 0.0, 0.192344], [-0.042941, -0.070227, 0.209592], [0.0, 0.0, -0.0], [-0.025763, -0.033951, 0.022106], [0.065812, 0.018559, 0.257876], [-0.112735, -0.037718, 0.246926], [-0.011633, 0.000549, 0.342652], [-0.088649, -0.064675, 0.903667], [-0.000476, -0.026376, 0.006154], [0.028651, 0.070756, 0.351484], [-0.0, 0.0, 0.327899], [0.025112, -0.006061, 0.187743], [0.0, 0.0, 0.0], [-0.010275, 0.005049, 0.057165], [0.000237, 0.211386, 0.369544], [-0.0, -0.0, 0.14247], [-0.07481, -0.079527, 0.317948], [-0.0, 0.0, 0.0], [-0.254451, 0.123058, 0.04333], [0.919779, -0.005309, 0.003695], [-0.29559, 0.100383, -0.03995], [0.016777, -0.033411, 0.030874], [0.0, -0.0, 0.0], [-1.053514, -0.102602, 0.068821], [1.536088, -0.000815, 0.0124], [0.018186, 0.107768, -0.095864], [-0.068953, 0.015874, -0.023812], [-0.0, -0.0, 0.0]], 0.8999361634254456]]
def timeline(c,L):
    o=c.scene.kpd;p=c.scene.kimodo_bridge
    if not o.timeline:
        return [(0,round(getattr(p,'duration_seconds',o.seconds)*30),0,L,'Auto',p.prompt.strip())]
    rows=[];a=0;f=0
    for s in o.sections:
        b=L*s.end/100
        n=round(30*((b-a)/s.speed if s.by_speed else s.seconds))
        if b<=a or n<15:raise ValueError('Increase section length or duration (minimum 15 frames)')
        rows.append((f,f+n,a,b,s.action,s.prompt.strip()))
        f+=n;a=b
    if not rows or abs(a-L)>.0001:raise ValueError('Last section must end at 100%')
    if f>900:raise ValueError('Keep total duration within 30 seconds')
    return rows

def ground_runs(c,pts):
    # Restrict gap detection to a floor mesh which actually supports the route.
    dg=c.evaluated_depsgraph_get();z=c.scene.kpd.z
    floors=[]
    for obj in c.visible_objects:
        if obj.type!='MESH' or obj.find_armature() or obj.get('kpd_ignore'):continue
        ev=obj.evaluated_get(dg)
        if (obj==c.scene.kpd.floor_mesh if c.scene.kpd.floor_mesh else abs(max((ev.matrix_world@Vector(v)).z for v in ev.bound_box)-z)<.06):
            inv=ev.matrix_world.inverted_safe()
            floors.append((ev,inv,inv.to_3x3()@Vector((0,0,-1)),max((ev.matrix_world@Vector(v)).z for v in ev.bound_box)+1))
    if not floors:return []
    missing=[]
    for i,p in enumerate(pts):
        if not any(ev.ray_cast(inv@Vector((p.x,p.y,top)),v)[0] for ev,inv,v,top in floors):missing.append(i)
    return [r for r in np.split(missing,np.where(np.diff(missing)>1)[0]+1) if len(r)>=4]

def inspect_path(c):
    o=c.scene.kpd;_,L=samples(o.route,2)
    pts,_=samples(o.route,max(101,math.ceil(L/.025)+1),o.reverse and not sparse(o),True)
    xy=np.array([(v.x,v.y) for v in pts]);ds=np.linspace(0,L,len(xy))
    ev=[];risk=np.zeros(len(pts),bool)
    if o.avoid:
        for normal,offset,top,name in obstacles(c):
            obj=c.scene.objects.get(name)
            ob=obj.evaluated_get(c.evaluated_depsgraph_get())
            bottom=min((ob.matrix_world@Vector(v)).z for v in ob.bound_box)-o.z
            if bottom>o.height:continue
            h=top-o.z;outside=(xy@normal-offset).max(axis=1)
            ids=np.flatnonzero(outside<=.018)
            risk|=(outside>.018)&(outside<o.width)
            for r in np.split(ids,np.where(np.diff(ids)>1)[0]+1):
                if not len(r):continue
                a,b=ds[r[0]],ds[r[-1]]
                label='Duck' if bottom>.85 else 'Stairs' if 'stair' in name.lower() else 'Step' if h<.28 else 'Jump' if h<.85 else 'Vault' if h<=1.2 else 'Climb' if h<=1.85 else 'Block'
                if len(r)>=10 and bottom<.4 and h>.28:
                    inv=ob.matrix_world.inverted_safe()
                    down=inv.to_3x3()@Vector((0,0,-1))
                    levels=[]
                    for j in r:
                        hit,loc,_,_=ob.ray_cast(inv@Vector((*xy[j],top+.1)),down)
                        if hit:levels.append((ob.matrix_world@loc).z)
                    differences=np.diff(levels)
                    rises=differences[abs(differences)>.05]
                    if len(rises)>=2 and np.max(abs(rises))<.35 and abs(rises.sum())>.75*abs(rises).sum():label='Stairs'
                if b-a>1.8 and label in ('Jump','Vault'):label='Block'
                ev.append([a,b,h,name,label,bottom])
        for r in ground_runs(c,pts):
            a,b=ds[r[0]],ds[r[-1]]
            if not any(x[0]<=a and x[1]>=b for x in ev):ev.append([a,b,0.,'Floor gap','Gap' if b-a<=1.8 else 'Block',0])
    ev.sort()
    return L,ds,xy,ev,risk

def build(c,preview=False):
    sync_markers(c)
    o=c.scene.kpd;L,ds,xy,events,risk=inspect_path(c)
    rows=timeline(c,L);n=rows[-1][1]
    progress=np.zeros(n)
    for f,g,a,b,action,_ in rows:
        u=np.arange(g-f)/(g-f-(g==n))
        if action=='Accelerate':u=.35*u+.65*u*u
        if action=='Stop':u=1-(1-u)**2
        progress[f:g]=a+(b-a)*u
    # Ease section boundaries and slow down near corners.
    tangent=np.gradient(xy,axis=0)
    ang=np.unwrap(np.arctan2(tangent[:,1],tangent[:,0]))
    k=min(12,len(ds)//3)
    cost=1+np.minimum(1.4,abs(np.roll(ang,-k)-np.roll(ang,k))*.55)
    cost[:k]=cost[-k:]=1
    for f,g,a,b,_,_ in rows:
        xx=np.linspace(a,b,max(4,int((b-a)*40)))
        ww=np.cumsum(np.interp(xx,ds,cost));ww=(ww-ww[0])/(ww[-1]-ww[0])
        progress[f:g]=np.interp((progress[f:g]-a)/(b-a),ww,xx)
    progress=np.convolve(np.pad(progress,3,mode='edge'),[.04,.1,.21,.3,.21,.1,.04],'valid')
    progress[0]=0;progress[-1]=L
    timed=marker_times(o,n)
    if timed:
        progress=np.interp(np.arange(n),*zip(*timed))
    issues=[];moves=[];used=set();anchors=[(0,0.)]
    for a,b,h,name,auto,bottom in events:
        idx=sum(x['name']==name for x in moves)+1
        key=o.route.name+' | '+name+' #'+str(idx)
        used.add(key)
        e=o.events.get(key)
        if e is None:
            e=o.events.add();e.name=key
        mid=(a+b)/2
        row=next(x for x in rows if x[3]>=mid)
        kind=e.action if e.action!='Auto' else row[4] if row[4] in actions[4:11]+['Block'] else auto
        center=int(np.argmin(abs(progress-mid)))
        lo=a-e.before;hi=b+e.after
        d=12 if kind in ('Jump','Gap','Vault') else min(36,max(8,round((b-a+.6)*n/L/2)))
        bad=kind=='Block' or (kind in ('Jump','Gap','Vault') and (h>1.45 or b-a>1.8)) or (kind=='Duck' and bottom<.85) or (kind=='Step' and h>.45) or (kind=='Climb' and h>2.1)
        if kind in ('Jump','Gap','Vault'):
            if moves:
                prior=moves[-1]
                if lo<=prior['hi'] and prior['kind'] in ('Jump','Gap','Vault'):
                    split=(a+prior['b'])/2
                    prior['hi']=split-.025;anchors[-1]=(prior['end'],prior['hi']);lo=split+.025
                    if prior['hi']-prior['b']<.35:bad=True
            lo=max(.01,lo);hi=min(L-.01,hi)
            if a-lo<.35 or hi-b<.35 or center-d<=anchors[-1][0] or center+d>=n-1:bad=True
            if not bad:anchors.extend([(center-d,lo),(center,mid),(center+d,hi)])
        if bad:issues.append(name+' needs more space, time or another action')
        e.info=f'{name} | {kind} | {h:.2f} m | F{max(1,center-d+1)}-{min(n,center+d+1)}'
        moves.append(dict(a=a,b=b,h=h,name=name,key=key,kind=kind,center=center,start=max(0,center-d),end=min(n-1,center+d),lo=lo,hi=hi,bad=bad,side=e.side))
    if issues and not preview:raise ValueError(issues[0])
    if preview:
        for i in range(len(o.events)-1,-1,-1):
            if o.events[i].name.startswith(o.route.name+' | ') and o.events[i].name not in used:o.events.remove(i)
    if not issues:
        anchors.append((n-1,L));anchors.sort()
        for f,distance in timed[1:-1]:
            if any(i==f and abs(a-distance)>.01 for i,a in anchors):
                raise ValueError('Waypoint conflicts with a jump at frame '+str(f+1))
            if not any(i==f for i,a in anchors):anchors.append((f,distance))
        for f,g,a,b,_,_ in rows[1:]:
            if any(m['start']<=f<=m['end'] for m in moves):
                issues.append('Move section boundary away from obstacle')
                if not preview:raise ValueError(issues[-1])
            else:
                if (f,a) not in anchors:anchors.append((f,a))
        anchors.sort()
        if any(x[1]>=y[1] for x,y in zip(anchors,anchors[1:])):
            issues.append('Move section boundary away from obstacle')
            if not preview:raise ValueError(issues[-1])
        else:progress=np.interp(progress,[progress[i] for i,v in anchors],[v for i,v in anchors])
    track=np.stack([np.interp(progress,ds,x) for x in xy.T],1)
    alerts=np.interp(progress,ds,risk.astype(float))>.5
    for m in moves:
        if not m['bad']:alerts[m['start']:m['end']+1]=False
    for f,p,v in markers(o,n) if timed else []:
        track[f]=[p.x,p.y]
    return rows,track,moves,issues,alerts,progress

def prepare(c,style):
    from mathutils import Quaternion
    opt=c.scene.kpd
    rows,track,moves,issues,risk,progress=build(c)
    n=len(track)
    path=(track-track[0])*[1.,-1.]
    keys=[];rot=[];root=[]
    for m in moves:
        if m['kind'] not in ('Jump','Gap','Vault'):continue
        center=m['center'];h=m['h']
        for dt,pose,y in REFERENCE:
            i=center+dt
            v=path[min(n-1,i+4)]-path[max(0,i-4)]
            angles=[r[:] for r in pose]
            r=Vector(angles[0])
            q=Quaternion((0,1,0),math.atan2(v[0],v[1]))@Quaternion(r.normalized(),r.length)
            angles[0]=list(q.axis*q.angle)
            height=y if abs(dt)==12 else y+max(0,h+opt.clearance-.15 if m["kind"]=="Vault" else h+opt.clearance+.12)
            keys.append(i);rot.append(angles);root.append([path[i,0],height,path[i,1]])
    ids=[i for i in range(n) if i not in keys]
    constraints=[dict(type='root2d',frame_indices=ids,smooth_root_2d=path[ids].tolist())]
    if keys:constraints.append(dict(type='fullbody',frame_indices=keys,local_joints_rot=rot,root_positions=root,smooth_root_2d=path[keys].tolist()))

    hints={'Jump':'jump over the barrier and land with bent knees','Vault':'plant a hand on the wall and speed vault over it','Duck':'lower the head and duck under the beam','Step':'step up and down over a low curb','Climb':'grip the upper edge and climb onto and down the wall','Stairs':'walk up the steps with alternating feet','Gap':'leap across the gap and absorb the landing','Stop':'slow down to a complete stop','Recover':'recover balance with the arms','Accelerate':'accelerate smoothly into a run'}
    prompts=[];dur=[]
    for f,g,a,b,action,txt in rows:
        if opt.control_mode=='Dance':txt=opt.dance+', '+(txt if opt.timeline else '')
        words=[txt or ('A person moves forward' if action=='Auto' else 'A person '+hints.get(action,action.lower()))]
        if action!='Auto' and txt:words.append(hints.get(action,action.lower()))
        for m in moves:
            if f<=m['center']<g:
                words.append(hints[m['kind']]+' at '+str(round(m['a']-a))+' meters')
        words.append({'Natural':'natural weight shifts and relaxed balance','Athletic':'powerful athletic strides and quick recovery','Cinematic':'expressive controlled movement with smooth anticipation'}[style])
        prompts.append(', '.join(words).replace('.',',').strip(' ,'))
        dur.append(str((g-f+.000001)/30))
    # The imported path also carries support height for steps and platforms.
    support=terrain(opt,track)-opt.z
    for m in moves:
        if m['kind'] in ('Step','Stairs','Climb'):
            w=min(.45,max(.1,m['h']*.45))
            u=np.clip(np.minimum(progress-m['a']+w,m['b']+w-progress)/w,0,1)
            lift=u*u*(3-2*u)*m['h']
            if m['kind']=='Stairs':
                obj=c.scene.objects.get(m['name'])
                if obj:
                    obj=obj.evaluated_get(c.evaluated_depsgraph_get())
                    inv=obj.matrix_world.inverted_safe()
                    down=inv.to_3x3()@Vector((0,0,-1))
                    for j in np.flatnonzero(u>0):
                        hit,loc,_,_=obj.ray_cast(inv@Vector((*track[j],opt.z+m['h']+1)),down)
                        lift[j]=(obj.matrix_world@loc).z-opt.z if hit else 0.
                    lift=np.convolve(lift,[.1,.2,.4,.2,.1],'same')
            support=np.maximum(support,lift)
    return [Vector((x,y,z)) for (x,y),z in zip(track,support)],constraints,moves,'. '.join(prompts)+'.',' '.join(dur)

overlay=None
def clear_overlay():
    global overlay
    if overlay:bpy.types.SpaceView3D.draw_handler_remove(overlay,'WINDOW');overlay=None

def paint(scene,lines,labels):
    import gpu,blf
    from gpu_extras.batch import batch_for_shader
    c=bpy.context
    if c.scene.as_pointer()!=scene or not c.region_data:return
    sh=gpu.shader.from_builtin('UNIFORM_COLOR');sh.bind()
    for color,verts in lines.items():
        if not verts:continue
        sh.uniform_float('color',color);screen=[]
        for a,b in zip(verts[::2],verts[1::2]):
            x=vu.location_3d_to_region_2d(c.region,c.region_data,Vector(a));y=vu.location_3d_to_region_2d(c.region,c.region_data,Vector(b))
            if x and y:screen.extend([(x.x,x.y,0),(y.x,y.y,0)])
        if screen:batch_for_shader(sh,'LINES',{'pos':screen}).draw(sh)
    blf.size(0,13);blf.color(0,1,1,1,1)
    for point,text in labels:
        q=vu.location_3d_to_region_2d(c.region,c.region_data,Vector(point))
        if q:blf.position(0,q.x,q.y,0);blf.draw(0,text)

def preview_plan(c):
    global overlay
    o=c.scene.kpd;clear_overlay()
    rows,track,moves,issues,risk,progress=build(c,True)
    green=(.05,1,.25,1);red=(1,.03,.03,1);blue=(.08,.5,1,1);yellow=(1,.8,.02,1);purple=(.85,.2,1,1)
    lines={x:[] for x in (green,red,blue,yellow,purple)};labels=[]
    if sparse(o):
        for f,p,v in markers(o,len(track)):
            labels.append((p+Vector((0,0,.24)),'F'+str(f+1)))
            if v.facing:
                d=Vector((math.sin(v.angle),-math.cos(v.angle),0))
                tip=p+d*.5
                lines[yellow].extend((p,tip))
                for sign in (-1,1):lines[yellow].extend((tip,tip-d*.12+Vector((-d.y,d.x,0))*.07*sign))
    if o.control_mode=='Mixed' or o.use_pins:
        for pin in o.pins:
            if not pin.active or pin.kind=='Waypoint':continue
            if pin.kind=='Pose' and pin.pose and 1<=pin.frame<=len(track):
                origin=Vector((*track[pin.frame-1],o.z))
                sk={k:origin+Vector((x,-z,y)) for k,(x,y,z) in json.loads(pin.pose).items()}
                for chain in (['Hips','Spine1','Spine2','Chest','Neck1','Head'],*[['Chest',s+'Arm',s+'ForeArm',s+'Hand'] for s in ('Left','Right')],*[['Hips',s+'Leg',s+'Shin',s+'Foot',s+'ToeBase'] for s in ('Left','Right')]):
                    for u,v in zip(chain,chain[1:]):
                        if u in sk and v in sk:lines[yellow].extend((sk[u],sk[v]))
                labels.append((sk['Head'],'Pose F'+str(pin.frame)))
            elif pin.obj:labels.append((pin.obj.matrix_world.translation.copy(),pin.kind+' F'+str(pin.frame)))
    prev=None;floor=terrain(o,track)
    for i,(x,y) in enumerate(track):
        color=green;z=floor[i]+.07
        for m in moves:
            if m['start']<=i<=m['end']:
                u=(i-m['start'])/max(1,m['end']-m['start'])
                color=red if m['bad'] else yellow if u<.2 else purple if u>.8 else blue
                if m['kind']!='Duck':z+=4*u*(1-u)*(m['h']+o.clearance+.15)
                if i in (m['start'],m['end']) and m['kind'] in ('Jump','Vault','Gap'):
                    labels.append(((x,y,z+.1),('Launch ' if i==m['start'] else 'Land ')+str(i+1)))
                if i==m['center']:labels.append(((x,y,z+.18),m['kind']+' F'+str(i+1)))
        if risk[i] and color==green:color=red
        pt=Vector((x,y,z))
        if prev is not None:lines[color].extend((prev,pt))
        prev=pt
        if i%30==0 and i+1<len(track):
            v=Vector(track[i+1]-track[i]).to_3d();speed=v.length*30;v.normalize()
            side=Vector((-v.y,v.x,0))
            for sign in (-1,1):lines[color].extend((pt,pt-v*.2+side*.1*sign))
            labels.append((pt+side*.36,f'{speed:.1f} m/s'))
            ring=[pt+Vector((o.width*math.cos(t),o.width*math.sin(t),0)) for t in np.linspace(0,math.tau,17)]
            for a,b in zip(ring,ring[1:]):lines[color].extend((a,b))
            for a in (ring[0],ring[8]):lines[color].extend((a,a+Vector((0,0,o.height))))
    overlay=bpy.types.SpaceView3D.draw_handler_add(paint,(c.scene.as_pointer(),lines,labels),'WINDOW','POST_PIXEL')
    o.obstacle_ui=True
    o.message=issues[0] if issues else f'{len(moves)} encounters | {len(track)} frames | {int(risk.sum())} proximity frames'
    return moves

class KPD_Scan(Operator):
    bl_idname='kpd.scan';bl_label='Preview / Refresh Plan'
    def execute(self,c):
        try:preview_plan(c)
        except Exception as exc:c.scene.kpd.message=str(exc);self.report({'ERROR'},str(exc));return {'CANCELLED'}
        return {'FINISHED'}

def bones(t):
    return {b.name.split(':')[-1]:b for b in t.pose.bones}

def aim(b,v):
    if v.length<1e-5:return
    mat=b.matrix.copy()
    rot=(b.tail-b.head).rotation_difference(v)
    new=rot.to_matrix().to_4x4()@mat;new.translation=mat.translation
    b.matrix=new
    keyrot(b)

def keyrot(b):
    prop='rotation_quaternion' if b.rotation_mode=='QUATERNION' else 'rotation_axis_angle' if b.rotation_mode=='AXIS_ANGLE' else 'rotation_euler'
    b.keyframe_insert(data_path=prop,group=b.name)

def reach(t,upper,lower,end,goal,blend):
    # Two-link IK in armature space with the original bend plane.
    a=upper.head.copy();b=lower.head.copy();d=end.head.copy()
    target=d.lerp(t.matrix_world.inverted_safe()@goal,blend)
    l1=(b-a).length;l2=(d-b).length
    if min(l1,l2)<.0001 or (target-a).length<.001:return
    axis=(target-a).normalized()
    pole=b-a-axis*(b-a).dot(axis)
    if pole.length<1e-5:return
    dist=min(l1+l2-.00001,max(abs(l1-l2)+.00001,(target-a).length))
    along=(dist*dist+l1*l1-l2*l2)/(2*dist)
    offset=axis*along+pole.normalized()*math.sqrt(max(0,l1*l1-along*along))
    orient=end.matrix.copy()
    aim(upper,offset);bpy.context.view_layer.update()
    aim(lower,a+axis*dist-lower.head);bpy.context.view_layer.update()
    orient.translation=end.head;end.matrix=orient;keyrot(end)

def palm_flat(t,rig,side,w):
    from mathutils import Matrix,Quaternion
    hand=rig.get(side+'Hand');index=rig.get(side+'HandIndex1');pinky=rig.get(side+'HandPinky1')
    if not hand or not index or not pinky:return
    bpy.context.view_layer.update()
    x=(index.head-pinky.head).normalized()
    y=(index.head+pinky.head)*.5-hand.head
    y=(y-x*y.dot(x)).normalized()
    if y.length<.1:return
    up=(t.matrix_world.inverted_safe().to_3x3()@Vector((0,0,1))).normalized()
    v=y-up*y.dot(up)
    if v.length<.15:v=x.cross(up)
    v.normalize()
    across=v.cross(up)
    if across.dot(x)<0:across.negate()
    basis=Matrix((x,y,x.cross(y))).transposed()
    target=Matrix((across,v,across.cross(v))).transposed()
    q=Quaternion().slerp((target@basis.transposed()).to_quaternion(),w)
    mat=hand.matrix.copy()
    new=q.to_matrix().to_4x4()@mat;new.translation=mat.translation
    hand.matrix=new;keyrot(hand)
    thumb=rig.get(side+'HandThumb1');tip=rig.get(side+'HandThumb3')
    if thumb and tip:
        bpy.context.view_layer.update()
        delta=tip.tail-thumb.head
        depth=(t.matrix_world@hand.head).z-(t.matrix_world@tip.tail).z
        if depth>.018:
            lifted=delta+t.matrix_world.inverted_safe().to_3x3()@Vector((0,0,(depth-.012)*w))
            aim(thumb,delta.rotation_difference(lifted)@(thumb.tail-thumb.head))
    for finger in ('Index','Middle','Ring','Pinky'):
        for k in ('1','2','3'):
            bone=rig.get(side+'Hand'+finger+k)
            if bone and bone.rotation_mode=='QUATERNION':
                bone.rotation_quaternion=bone.rotation_quaternion.slerp(Quaternion(),w);keyrot(bone)

def lean_for_contact(t,rig,side,goal,weight):
    arm=rig.get(side+'Arm');fore=rig.get(side+'ForeArm');hand=rig.get(side+'Hand')
    if not arm or not fore or not hand:return
    g=t.matrix_world.inverted_safe()@goal
    length=(arm.head-fore.head).length+(fore.head-hand.head).length
    chain=[rig[k] for k in ('Spine','Spine1','Spine2') if k in rig]
    for b in chain:
        shoulder=arm.head.copy()
        if (shoulder-g).length<=length*.98:break
        a=shoulder-b.head;target=g-b.head
        if min(a.length,target.length)<1e-5:continue
        q=a.rotation_difference(target)
        from mathutils import Quaternion
        angle=min(.26,q.angle,(shoulder-g).length/length*.22)*weight
        aim(b,Quaternion(q.axis,angle)@(b.tail-b.head))
        bpy.context.view_layer.update()

def cleanup(sc,t,pts,moves,z,contacts=None):
    o=sc.kpd;rig=bones(t);n=len(pts)
    smooth=[b for name,b in rig.items() if name in ('Hips','Spine','Spine1','Spine2') and b.rotation_mode=='QUATERNION']
    rotations=[];feet={'Left':[],'Right':[]};targets={}
    for i in range(n):
        sc.frame_set(i+1)
        rotations.append([b.rotation_quaternion.copy() for b in smooth])
        for side in feet:
            if side+'Foot' not in rig:continue
            foot=rig[side+'Foot'];toe=rig.get(side+'ToeBase',foot)
            feet[side].append((t.matrix_world@foot.head,t.matrix_world@toe.head))
    if o.plant:
        for side,arr in feet.items():
            if not arr:continue
            ground=np.array([min(a.z,b.z)-pts[i].z-z for i,(a,b) in enumerate(arr)])
            sole=float(np.clip(np.percentile(ground,6),.015,.12))
            start=None
            for i in range(n+1):
                planted=i<n and ground[i]<sole+.055 and (arr[i][0]-arr[max(0,i-1)][0]).length<.065
                if planted and contacts is not None:
                    k=0 if side=='Left' else 3
                    planted=bool(np.max(contacts[i,k:k+3])>.5)
                if planted and start is None:start=i
                if not planted and start is not None:
                    if i-start>=3:
                        anchor=arr[(start+i)//2][0].copy()
                        for j in range(start,i):
                            a,b=arr[j];goal=anchor.copy();goal.z=a.z+sole-ground[j]
                            if (goal-a).length<.24:targets.setdefault(j,[]).append((side,'Leg',goal,min(1,(j-start+1)/3,(i-j)/3)))
                    start=None
    for m in moves:
        if m['kind'] not in ('Jump','Vault'):continue
        center=m['center']
        for side,arr in feet.items():
            if not arr:continue
            for j in range(max(0,center-10),min(n,center+11)):
                a,b=arr[j];w=min(1,(11-abs(j-center))/5)
                correction=min(.36,max(0,z+m['h']+o.clearance+.045-min(a.z,b.z)))
                if correction:targets.setdefault(j,[]).append((side,'Leg',a+Vector((0,0,correction)),w))
    if o.palms:
        for m in moves:
            if m['kind'] not in ('Vault','Climb'):continue
            obj=sc.objects.get(m['name'])
            if not obj:continue
            center=m['center'];v=(pts[min(n-1,center+2)]-pts[max(0,center-2)]).to_2d().normalized()
            for side in ('Left','Right'):
                if m['side'] not in (side,'Both'):continue
                goal=pts[center].copy()+Vector((v.y,-v.x,0))*(.19 if side=='Right' else -.19)
                goal.z=z+m['h']+.06
                inv=obj.matrix_world.inverted_safe()
                hit,loc,_,_=obj.ray_cast(inv@(goal+Vector((0,0,.2))),inv.to_3x3()@Vector((0,0,-1)))
                if not hit:continue
                goal=obj.matrix_world@loc+Vector((0,0,.045))
                for j in range(max(0,center-7),min(n,center+5)):
                    targets.setdefault(j,[]).append((side,'Arm',goal,min(1,(j-center+8)/4,(center+5-j)/4)))
    for i in range(n):
        if not targets.get(i) and not o.stabilize:continue
        sc.frame_set(i+1)
        if o.stabilize and 0<i<n-1:
            for j,b in enumerate(smooth):
                q=rotations[i-1][j].slerp(rotations[i+1][j],.5)
                b.rotation_quaternion=rotations[i][j].slerp(q,o.stabilize);keyrot(b)
        if targets.get(i):bpy.context.view_layer.update()
        arms=[task for task in targets.get(i,[]) if task[1]=='Arm']
        for side,limb,goal,w in arms:
            lean_for_contact(t,rig,side,goal,w/len(arms))
        if arms:
            # Lower the body only during support and preserve the existing foot targets.
            drop=0.
            for side,_,goal,w in arms:
                if not all(side+x in rig for x in ('Arm','ForeArm','Hand')):continue
                a,b,d=[t.matrix_world@rig[side+x].head for x in ('Arm','ForeArm','Hand')]
                radius=((a-b).length+(b-d).length)*.993
                horizontal=(a-goal).to_2d().length
                if horizontal<radius:drop=max(drop,(a.z-goal.z-math.sqrt(radius**2-horizontal**2))*w)
            drop=min(.13,drop)
            if drop>0:
                t.location.z-=drop;t.keyframe_insert(data_path='location',frame=i+1,group='Root Travel')
                bpy.context.view_layer.update()
                for side in feet:
                    if feet[side] and not any(x[0]==side and x[1]=='Leg' for x in targets[i]):
                        targets[i].insert(0,(side,'Leg',feet[side][i][0],1.))
        for side,limb,goal,w in targets.get(i,[]):
            names=('UpLeg','Leg','Foot') if limb=='Leg' else ('Arm','ForeArm','Hand')
            chain=[rig.get(side+x) for x in names]
            if all(chain):
                reach(t,*chain,goal,w)
                if limb=='Arm':palm_flat(t,rig,side,w)

def audit(c):
    from mathutils.bvhtree import BVHTree
    sc=c.scene;t=sc.kimodo_bridge.target_armature
    if not t:raise ValueError('Select the character rig')
    meshes=[o for o in c.visible_objects if o.type=='MESH' and o.find_armature()==t]
    if not meshes:raise ValueError('Show the skinned character mesh')
    original=sc.frame_current;hits=[];dg=c.evaluated_depsgraph_get()
    def tree(o):
        ob=o.evaluated_get(dg);me=ob.data
        return BVHTree.FromPolygons([ob.matrix_world@v.co for v in me.vertices],[p.vertices[:] for p in me.polygons])
    try:
        obs=[(name,tree(sc.objects[name])) for _,_,_,name in obstacles(c)]
        for i in range(sc.frame_start,sc.frame_end+1):
            sc.frame_set(i)
            for obj in meshes:
                ob=obj.evaluated_get(dg);bb=np.array([tuple(ob.matrix_world@Vector(v)) for v in ob.bound_box])
                body=None
                for name,bvh in obs:
                    box=sc.objects[name];bounds=np.array([tuple(box.matrix_world@Vector(v)) for v in box.bound_box])
                    if np.any(bounds.min(0)>bb.max(0)) or np.any(bounds.max(0)<bb.min(0)):continue
                    if body is None:body=tree(obj)
                    if body.overlap(bvh):hits.append((i,name))
    finally:sc.frame_set(original)
    o=sc.kpd;o.message=f'{len(set(i for i,name in hits))} intersecting frames'+(' | First '+str(hits[0]) if hits else '')
    if t.animation_data and t.animation_data.action:t.animation_data.action['kpd_hits']=json.dumps(hits)
def set_take(sc,item):
    t=item.rig
    if not t or not item.clip:raise ValueError('Take or rig missing')
    ad=t.animation_data_create()
    if ad.action:ad.action.use_fake_user=True
    ad.action=item.clip
    if len(item.clip.slots)==1:ad.action_slot=item.clip.slots[0]
    sc.frame_start,sc.frame_end=map(int,item.clip.frame_range)
    sc.kimodo_bridge.target_armature=t
    if item.source:sc.kimodo_bridge.source_armature=item.source
    sc.kimodo_bridge.last_bvh=item.file
    sc.frame_set(sc.frame_start)

class KPD_Action(Operator):
    bl_idname='kpd.action';bl_label='Path tools';bl_options={'UNDO'}
    op:StringProperty()
    index:IntProperty()
    def execute(self,c):
        o=c.scene.kpd
        try:
            if self.op=='hide':clear_overlay();return {'FINISHED'}
            if job or c.scene.kimodo_bridge.is_running:raise ValueError('Wait for generation')
            if self.op in {'Waypoint','Pose','LeftHand','RightHand','LeftFoot','RightFoot','sync','export','select_pin','remove_pin','recapture'}:
                pin_op(c,self.op,self.index)
                return {'FINISHED'}
            if self.op=='split':
                if not o.sections:
                    first=o.sections.add();first.seconds=getattr(c.scene.kimodo_bridge,'duration_seconds',o.seconds)
                start=0
                for i,s in enumerate(o.sections):
                    if start<o.boundary<s.end:
                        frac=(o.boundary-start)/(s.end-start)
                        new=o.sections.add()
                        for k in ('action','prompt','end','speed','by_speed'):setattr(new,k,getattr(s,k))
                        new.seconds=s.seconds*(1-frac);s.seconds*=frac;s.end=o.boundary
                        o.sections.move(len(o.sections)-1,i+1);o.timeline=True;break
                    start=s.end
                else:raise ValueError('Choose an interior split position')
            elif self.op=='add':o.sections.add();o.timeline=True
            elif self.op=='remove':
                o.sections.remove(self.index)
                if o.sections:o.sections[-1].end=100
                else:o.timeline=False
            elif self.op=='take':set_take(c.scene,o.takes[self.index])
            elif self.op=='audit':audit(c)
            elif self.op=='handles':
                if c.mode!='OBJECT':raise ValueError('Use Object Mode')
                src=o.route;_,L=samples(src,2)
                pts,_=samples(src,max(3,round(L/.22)+1),False,True)
                data=bpy.data.curves.new('Route controls','CURVE');data.dimensions='3D';data.bevel_depth=.012
                sp=data.splines.new('BEZIER');sp.bezier_points.add(len(pts)-1)
                for v,q in zip(sp.bezier_points,pts):
                    v.co=q;v.handle_left_type=v.handle_right_type='VECTOR'
                obj=bpy.data.objects.new('Route controls',data);c.scene.collection.objects.link(obj)
                obj.hide_render=True
                for v in c.selected_objects:v.select_set(False)
                src.hide_set(True);o.route=obj;obj.select_set(True);c.view_layer.objects.active=obj
                bpy.ops.object.mode_set(mode='EDIT')
                bpy.ops.curve.select_all(action='DESELECT')
            clear_overlay()
        except Exception as ex:self.report({'ERROR'},str(ex));return {'CANCELLED'}
        return {'FINISHED'}

def button(layout,op,title,index=0):
    b=layout.operator('kpd.action',text=title);b.op=op;b.index=index

def director(l,c,o,L):
    box=l.box();box.prop(o,'timeline')
    if o.timeline:
        row=box.row();row.prop(o,'boundary');button(row,'split','Split')
        if not o.sections:button(box,'add','Add full path section')
        f=1;a=0
        for i,s in enumerate(o.sections):
            b=L*s.end/100
            n=round(30*((b-a)/s.speed if s.by_speed else s.seconds))
            sec=box.box();r=sec.row();r.label(text=f'F{f}-{f+n-1} | {a:.1f}-{b:.1f} m');button(r,'remove','Remove',i)
            r=sec.row();r.prop(s,'action',text='');r.prop(s,'end')
            sec.prop(s,'prompt');r=sec.row();r.prop(s,'by_speed');r.prop(s,'speed' if s.by_speed else 'seconds')
            f+=n;a=b
        box.label(text=f'Total {f-1} frames | {(f-1)/30:.2f} s')
    box=l.box();r=box.row();r.prop(o,'width');r.prop(o,'height')
    r=box.row();r.operator('kpd.scan');button(r,'hide','Hide preview')
    box.label(text='Green travel   Yellow launch   Blue crossing')
    box.label(text='Purple landing   Red proximity / blocked')
    box.prop(o,'obstacle_ui',text='Interactions from last scan')
    if o.obstacle_ui:
        for e in o.events:
            if not e.name.startswith(o.route.name+' | '):continue
            sub=box.box();sub.label(text=e.info);sub.prop(e,'action')
            r=sub.row();r.prop(e,'before');r.prop(e,'after');sub.prop(e,'side')
    box=l.box();box.prop(o,'take_ui')
    if o.take_ui:
        box.prop(o,'plant');box.prop(o,'palms');box.prop(o,'stabilize')
        if o.palms:box.prop(o,'vault_v12')
        box.prop(o,'style');box.prop(o,'seed')
        for i,t in enumerate(o.takes):
            if t.clip:button(box,'take','Play '+t.name,i)
        button(box,'audit','Check mesh intersections over frame range')

def attach_bridge():
    import sys
    kb=sys.modules.get('kimodo_bridge')
    if not kb or not hasattr(kb,'KIMODO_OT_generate_animation'):return 1.
    cls=kb.KIMODO_OT_generate_animation
    if hasattr(cls,'_kpd_previous'):return None
    previous=cls.execute
    def dispatch(self,context):
        opt=getattr(context.scene,'kpd',None)
        if opt and (opt.route or sparse(opt)):
            try:generate(context)
            except Exception as exc:self.report({'ERROR'},str(exc));return {'CANCELLED'}
            return {'FINISHED'}
        return previous(self,context)
    cls._kpd_previous=previous
    cls.execute=dispatch
    return None

def detach_bridge():
    import sys
    if bpy.app.timers.is_registered(attach_bridge):bpy.app.timers.unregister(attach_bridge)
    cls=getattr(sys.modules.get('kimodo_bridge'),'KIMODO_OT_generate_animation',None)
    if cls and hasattr(cls,'_kpd_previous'):
        cls.execute=cls._kpd_previous
        del cls._kpd_previous


def contact_spec(pts,moves):
    spec={}
    for m in moves:
        if m['kind']!='Vault':continue
        i=m['center'];v=(pts[i+2]-pts[i-2]).to_2d().normalized()
        goals={}
        for side in ('Left','Right'):
            if m['side'] not in (side,'Both'):continue
            point=(pts[i]-pts[0]).to_2d()+Vector((v.y,-v.x))*(.19 if side=='Right' else -.19)
            goals[side]=[point.x,m['h']+.055,-point.y]
        spec[i]=goals
    return spec

PREFLIGHT="import sys,json,runpy,torch\nfrom pathlib import Path\nfrom kimodo.skeleton import SOMASkeleton77\nfrom kimodo.geometry import axis_angle_to_matrix\nfrom kimodo.constraints import load_constraints_lst\npath=Path(sys.argv[sys.argv.index('--constraints')+1])\ndata=json.loads(path.read_text(encoding='utf8'))\nspec=json.loads(path.with_suffix('.contacts').read_text(encoding='utf8'))\nsk=SOMASkeleton77()\nthreads=torch.get_num_threads()\ntorch.set_num_threads(2)\nfor item in data:\n    if item['type']!='fullbody':continue\n    for i,frame in enumerate(item['frame_indices']):\n        contact=spec.get(str(frame))\n        if not contact:continue\n        base=torch.tensor(item['local_joints_rot'][i],dtype=torch.float32)\n        root=torch.tensor([item['root_positions'][i]],dtype=torch.float32)\n        delta=torch.zeros_like(base,requires_grad=True)\n        mask=torch.zeros_like(base)\n        mask[1:4]=.5\n        for side in contact:\n            for suffix in ('Shoulder','Arm','ForeArm'):\n                mask[sk.bone_index[side+suffix]]=1\n        for side in ('Left','Right'):\n            for suffix in ('Leg','Shin','Foot'):\n                mask[sk.bone_index[side+suffix]]=.65\n        keys=[sk.bone_index[side+'Hand'] for side in contact]\n        goal=torch.tensor(list(contact.values()),dtype=torch.float32)\n        feet=[sk.bone_index[k] for k in sk.foot_joint_names]\n        floor=goal[0,1]+.095\n        optimizer=torch.optim.Adam([delta],lr=.055)\n        for step in range(65):\n            optimizer.zero_grad()\n            angles=base+delta*mask\n            _,pos,_=sk.fk(axis_angle_to_matrix(angles[None]),root)\n            error=(pos[0,keys]-goal).square().sum()\n            collision=torch.relu(floor-pos[0,feet,1]).square().sum()\n            loss=error+3*collision+.001*delta.square().sum()\n            loss.backward()\n            optimizer.step()\n        if not torch.isfinite(angles).all():raise ValueError('Invalid vault pose')\n        print('Vault wrist residual in meters:',frame,float(error.detach().sqrt()),flush=True)\n        print('Foot clearance:',float(pos[0,feet,1].min().detach()-goal[0,1]+.055))\n        item['local_joints_rot'][i]=angles.detach().tolist()\ndef extend_vault(data,spec,lead,hold,lift):\n    root,body=data\n    positions=dict(zip(root['frame_indices'],root['smooth_root_2d']))\n    poses={f:(p,r,x) for f,p,r,x in zip(body['frame_indices'],body['local_joints_rot'],body['root_positions'],body['smooth_root_2d'])}\n    for key,goal in list(spec.items()):\n        i=int(key)\n        if i not in poses:continue\n        for dt in (-5,5):\n            p,r,x=poses[i+dt]\n            r[1]+=lift if dt<0 else lift*.45\n        if lead:\n            f=i-lead\n            p,r,x=poses[i-5]\n            xy=positions.pop(f)\n            poses[f]=(p,[xy[0],r[1]-.055,xy[1]],xy)\n        for dt in range(-hold,hold+1):\n            if dt==0:continue\n            p,r,x=poses[i]\n            xy=positions.pop(i+dt)\n            poses[i+dt]=(p,[xy[0],r[1],xy[1]],xy)\n            spec[str(i+dt)]=goal\n    ids=sorted(poses)\n    body.update(frame_indices=ids,local_joints_rot=[poses[i][0] for i in ids],root_positions=[poses[i][1] for i in ids],smooth_root_2d=[poses[i][2] for i in ids])\n    root.update(frame_indices=sorted(positions),smooth_root_2d=[positions[i] for i in sorted(positions)])\n\n\nif \"--vault-v12\" in sys.argv:\n    sys.argv.remove(\"--vault-v12\")\n    extend_vault(data,spec,9,2,.19)\n    for item in data:\n        if item['type']!='fullbody':continue\n        for i,frame in enumerate(item['frame_indices']):\n            contact=spec.get(str(frame))\n            if not contact:continue\n            base=torch.tensor(item['local_joints_rot'][i],dtype=torch.float32)\n            root=torch.tensor([item['root_positions'][i]],dtype=torch.float32)\n            delta=torch.zeros_like(base,requires_grad=True)\n            mask=torch.zeros_like(base)\n            mask[1:4]=.5\n            for side in contact:\n                for suffix in ('Shoulder','Arm','ForeArm'):\n                    mask[sk.bone_index[side+suffix]]=1\n            for side in ('Left','Right'):\n                for suffix in ('Leg','Shin','Foot'):\n                    mask[sk.bone_index[side+suffix]]=.65\n            keys=[sk.bone_index[side+'Hand'] for side in contact]\n            goal=torch.tensor(list(contact.values()),dtype=torch.float32)\n            feet=[sk.bone_index[k] for k in sk.foot_joint_names]\n            floor=goal[0,1]+.095\n            optimizer=torch.optim.Adam([delta],lr=.055)\n            for step in range(65):\n                optimizer.zero_grad()\n                angles=base+delta*mask\n                _,pos,_=sk.fk(axis_angle_to_matrix(angles[None]),root)\n                error=(pos[0,keys]-goal).square().sum()\n                collision=torch.relu(floor-pos[0,feet,1]).square().sum()\n                loss=error+3*collision+.001*delta.square().sum()\n                loss.backward()\n                optimizer.step()\n            if not torch.isfinite(angles).all():raise ValueError('Invalid vault pose')\n            print('Vault wrist residual in meters:',frame,float(error.detach().sqrt()),flush=True)\n            print('Foot clearance:',float(pos[0,feet,1].min().detach()-goal[0,1]+.055))\n            item['local_joints_rot'][i]=angles.detach().tolist()\n\ndef apply_controls(data,controls,sk):\n    import math\n    roots={};full={}\n    for item in data:\n        for j,f in enumerate(item['frame_indices']):\n            roots[f]=item['smooth_root_2d'][j]\n            if item['type']=='fullbody':full[f]=(item['local_joints_rot'][j],item['root_positions'][j])\n    heading={int(f):v for f,v in controls['heading'].items()}\n    chosen=set(controls['keep']) if controls['sparse'] else set(roots)\n    groups={}\n    ids=sorted(int(f) for f in controls['frames'])\n    if len(ids)>300:raise ValueError('Use at most 300 frames of pose and limb pins per clip')\n    for start in range(0,len(ids),32):\n        batch=ids[start:start+32]\n        poses=[];pelvis=[];targets=[];weights=[];names=[]\n        for f in batch:\n            row=controls['frames'][str(f)]\n            x,z=roots[f]\n            a=roots[max(0,f-2)];b=roots[min(len(roots)-1,f+2)]\n            yaw=math.atan2(b[0]-a[0],b[1]-a[1])\n            if f in heading:yaw=math.atan2(heading[f][1],heading[f][0])\n            pose=row.get('Pose',{})\n            if pose and f in full:raise ValueError('Move the captured pose away from automatic jump frame '+str(f+1))\n            if pose:\n                l=pose['LeftLeg'];r=pose['RightLeg']\n                yaw=math.atan2(r[2]-l[2],l[0]-r[0])\n            if f in full:angles,root=full[f]\n            else:\n                angles=[[0.,0.,0.] for _ in range(sk.nbjoints)];angles[0]=[0.,yaw,0.]\n                root=[x,pose.get('Hips',[0.,.98,0.])[1],z]\n            poses.append(angles);pelvis.append(root)\n            t=torch.zeros(sk.nbjoints,3);w=torch.zeros(sk.nbjoints,1)\n            for joint,pt in pose.items():\n                j=sk.bone_index[joint];t[j]=torch.tensor([x+pt[0],pt[1],z+pt[2]]);w[j]=1\n            limbs=tuple(sorted(k for k in row if k!='Pose'))\n            for joint in limbs:\n                j=sk.bone_index[joint];t[j]=torch.tensor(row[joint]);w[j]=12.\n            targets.append(t);weights.append(w)\n            names.append(() if pose or f in full else limbs)\n        base=torch.tensor(poses,dtype=torch.float32)\n        base[base.norm(dim=-1)<1e-6]=torch.tensor([.0002,-.0001,.0001])\n        root=torch.tensor(pelvis,dtype=torch.float32)\n        target=torch.stack(targets);weight=torch.stack(weights)\n        delta=torch.zeros_like(base,requires_grad=True)\n        opt=torch.optim.Adam([delta],lr=.06)\n        for _ in range(95):\n            opt.zero_grad()\n            _,pos,_=sk.fk(axis_angle_to_matrix(base+delta),root)\n            loss=((pos-target).square()*weight).sum()+.002*delta.square().sum()\n            loss.backward()\n            for j,f in enumerate(batch):\n                if f in heading or f in full:delta.grad[j,0]=0\n            opt.step()\n        solved=(base+delta).detach()\n        if not torch.isfinite(solved).all():raise ValueError('Invalid pose or target')\n        _,pos,_=sk.fk(axis_angle_to_matrix(solved),root)\n        for j,f in enumerate(batch):\n            err=(pos[j]-target[j]).norm(dim=-1)[weight[j,:,0]>5]\n            if len(err) and float(err.max())>.12:raise ValueError('Unreachable hand or foot target at frame '+str(f+1))\n            full.pop(f,None)\n            groups.setdefault(names[j],[]).append((f,solved[j].tolist(),pelvis[j]))\n    for f,(angles,p) in full.items():groups.setdefault((),[]).append((f,angles,p))\n    chosen-=set(ids)|set(full)\n    result=[]\n    for with_heading in (False,True):\n        frames=sorted(f for f in chosen if (f in heading)==with_heading)\n        if frames:\n            d=dict(type='root2d',frame_indices=frames,smooth_root_2d=[roots[f] for f in frames])\n            if with_heading:d['global_root_heading']=[heading[f] for f in frames]\n            result.append(d)\n    for names,entries in groups.items():\n        entries.sort(key=lambda x:x[0])\n        d=dict(type='end-effector' if names else 'fullbody',frame_indices=[v[0] for v in entries],local_joints_rot=[v[1] for v in entries],root_positions=[v[2] for v in entries],smooth_root_2d=[roots[v[0]] for v in entries])\n        if names:d['joint_names']=list(names)\n        result.append(d)\n    return result\nif '--kpd-controls' in sys.argv:\n    sys.argv.remove('--kpd-controls')\n    controls=json.loads(path.with_suffix('.controls').read_text(encoding='utf8'))\n    data=apply_controls(data,controls,sk)\n\npath.write_text(json.dumps(data),encoding='utf8')\nload_constraints_lst(str(path),sk)\ntorch.set_num_threads(threads)\nif '--check-only' not in sys.argv:\n    runpy.run_module('kimodo.scripts.generate',run_name='__main__')\n"
job=None
def generate(c,queue=None):
    global job
    import kimodo_bridge as kb
    sc=c.scene;p=sc.kimodo_bridge;opt=sc.kpd;t=p.target_armature
    if c.mode!='OBJECT':raise ValueError('Return to Object Mode')
    if job or p.is_running:raise ValueError("Generation already running")
    if not t or t.type!='ARMATURE' or t.parent or any(b.constraints for b in t.pose.bones):
        raise ValueError("Choose an unparented Mixamo rig without pose constraints")
    if not any(b.name.split(':')[-1]=='LeftUpLeg' for b in t.pose.bones):raise ValueError("Choose a Mixamo target")
    if sc.render.fps/sc.render.fps_base!=30:raise ValueError("Set scene to 30 fps for Kimodo")
    if not opt.route and not sparse(opt):raise ValueError('Choose a path')
    if queue is None:queue=['Natural','Athletic','Cinematic'] if opt.style=='All three' else [opt.style]
    style=queue[0]
    pts,constraints,moves,prompt,dur=prepare(c,style)
    seed=opt.seed+['Natural','Athletic','Cinematic'].index(style)
    out=kb._safe_output_dir(p.output_folder);out.mkdir(parents=True,exist_ok=True)
    stem=out/('path_'+str(time.time_ns()));js=stem.with_suffix('.json')
    js.write_text(json.dumps(constraints),encoding='utf8')
    cmd=[str(kb.PYTHON_EXE),'-m','kimodo.scripts.generate',prompt,'--model',kb.MODEL_NAME,'--duration',dur,'--constraints',str(js),'--num_samples','1','--diffusion_steps','100','--no-postprocess','--bvh','--bvh_standard_tpose','--output',str(stem),'--seed',str(seed)]
    spec=contact_spec(pts,moves) if opt.palms else {}
    controls=control_payload(c,pts,moves)
    custom=controls['sparse'] or bool(controls['frames'])
    if custom:
        js.with_suffix('.controls').write_text(json.dumps(controls),encoding='utf8')
        cmd.append('--kpd-controls')
    if spec or custom:
        js.with_suffix('.contacts').write_text(json.dumps(spec),encoding='utf8')
        cmd[1:3]=['-c',PREFLIGHT]
        if spec and opt.vault_v12 and kb.MODEL_NAME=='kimodo-soma-rp-v1.2':
            cmd.append('--vault-v12')
    env=kb._kimodo_environment();env.update(HF_HUB_OFFLINE='1',TRANSFORMERS_OFFLINE='1',HF_HUB_DISABLE_TELEMETRY='1',DO_NOT_TRACK='1',VSCMD_SKIP_SENDTELEMETRY='1',DOTNET_CLI_TELEMETRY_OPTOUT='1')
    with stem.with_suffix('.log').open('wb') as log:
        proc=subprocess.Popen(cmd,cwd=str(kb.REPO),env=env,stdout=log,stderr=subprocess.STDOUT,creationflags=getattr(subprocess,'CREATE_NO_WINDOW',0))
    job=(sc,t,pts,stem,proc,prompt,opt.z,moves,style,queue[1:])
    opt.message='Generating motion along path.';p.is_running=True
    if not bpy.app.timers.is_registered(finish):bpy.app.timers.register(finish,first_interval=1.0)
def align_waypoints(travel,pts,keep):
    keys=sorted(set(keep))
    errors=np.array([[pts[i].x,pts[i].y] for i in keys])-travel[keys]
    offsets=np.stack([np.interp(np.arange(len(pts)),keys,col) for col in errors.T],axis=1)
    return travel+offsets

def refine_targets(sc,t,pts,pins,z):
    if not pins.get('align') or not pins.get('frames'):return
    rig=bones(t);tasks={}
    for frame,row in pins['frames'].items():
        for name,xyz in row.items():
            if name=='Pose':continue
            goal=Vector((pts[0].x+xyz[0],pts[0].y-xyz[2],z+xyz[1]))
            for dt in range(-3,4):
                index=int(frame)+dt
                if not 0<=index<len(pts):continue
                weight=.5+.5*math.cos(math.pi*dt/4)
                item=tasks.setdefault(index,{})
                if name not in item or weight>item[name][0]:item[name]=(weight,goal)
    for index,row in sorted(tasks.items()):
        sc.frame_set(index+1)
        for name,(weight,goal) in row.items():
            side='Left' if name.startswith('Left') else 'Right'
            parts=('Arm','ForeArm','Hand') if name.endswith('Hand') else ('UpLeg','Leg','Foot')
            chain=[rig.get(side+k) for k in parts]
            if all(chain):reach(t,*chain,goal,weight)

def finish():
    global job
    import kimodo_bridge as kb
    if not job:return None
    sc,t,pts,stem,proc,prompt,z,moves,style,queue=job
    if proc.poll() is None:return 1.
    job=None
    if not sc or not t:return None
    p=sc.kimodo_bridge;opt=sc.kpd;p.is_running=False
    prev=t.animation_data.action if t.animation_data else None
    initial_location=t.location.copy()
    saved=sc.frame_current;old_range=(sc.frame_start,sc.frame_end)
    try:
        if proc.returncode:
            log=stem.with_suffix('.log')
            errors=[line for line in log.read_text(encoding='utf8',errors='replace').splitlines() if line.startswith('ValueError:')]
            raise ValueError(errors[-1] if errors else "Generation failed. See "+log.name)
        if bpy.context.scene!=sc or bpy.context.mode!='OBJECT':raise ValueError("Return to original scene in Object mode. BVH saved.")
        if prev:
            prev.use_fake_user=True
            if not any(v.clip==prev for v in opt.takes):
                backup=opt.takes.add();backup.clip=prev;backup.rig=t;backup.name='Original | '+prev.name
                backup.source=p.source_armature;backup.file=p.last_bvh
        bvh=stem.with_suffix('.bvh')
        s=next(o for o in kb._import_bvh_into_scene(bvh,.1) if o.type=='ARMATURE')
        p.source_armature=s;p.last_bvh=str(bvh)
        if kb._source_frame_range(s)!=(1,len(pts)):raise ValueError("Unexpected BVH duration")
        marker_file=stem.with_suffix('.controls')
        pins=json.loads(marker_file.read_text(encoding='utf8')) if marker_file.exists() else {}
        if pins.get('sparse'):
            with np.load(stem.with_suffix('.npz'),allow_pickle=False) as motion:
                roots=motion['root_positions']
                if len(roots)!=len(pts):raise ValueError('Unexpected root track length')
                travel=(roots[:,[0,2]]-roots[0,[0,2]])*[1.,-1.]+[pts[0].x,pts[0].y]
                if pins.get('align'):
                    travel=align_waypoints(travel,pts,pins['keep'])
                for pt,xy in zip(pts,travel):pt.x,pt.y=map(float,xy)
        old=(p.full_rotation_duplicate,p.copy_root_motion,p.root_motion_strength)
        try:
            p.full_rotation_duplicate=False;p.copy_root_motion=True;p.root_motion_strength=1.
            kb._full_rotation_retarget(bpy.context,s,t,p)
        finally:p.full_rotation_duplicate,p.copy_root_motion,p.root_motion_strength=old
        act=t.animation_data.action;act.name='Path | '+prompt[:40];act['prompt']=prompt
        hips=next(b for b in t.pose.bones if b.name.split(':')[-1]=='Hips')
        sc.frame_set(1);initial=t.location.z
        for f,pt in enumerate(pts,1):
            sc.frame_set(f);h=t.matrix_world@hips.head
            t.location.x+=pt.x-h.x;t.location.y+=pt.y-h.y
            t.location.z=(s.matrix_world@s.pose.bones['Hips'].head).z-(t.matrix_world.to_3x3()@hips.bone.head_local).z+z+pt.z
            t.keyframe_insert(data_path='location',frame=f,group='Root Travel')
        contacts=None
        if stem.with_suffix('.npz').exists():
            with np.load(stem.with_suffix('.npz'),allow_pickle=False) as motion:
                if 'foot_contacts' in motion and motion['foot_contacts'].shape==(len(pts),6):
                    contacts=motion['foot_contacts']
        cleanup(sc,t,pts,moves,z,contacts)
        refine_targets(sc,t,pts,pins,z)
        sc.frame_start=1;sc.frame_end=len(pts)
        sc.frame_set(1);s.hide_set(True)
        act.use_fake_user=True;act.name='KPD '+style+' | '+stem.name
        take=opt.takes.add();take.rig=t;take.clip=act;take.source=s;take.file=str(bvh);take.name=style+' '+str(len(opt.takes))
        act['kpd_plan']=json.dumps(moves)
        opt.message='Path baked | '+str(len(pts))+' frames'
        p.status=opt.message
        if queue:
            try:
                if p.target_armature!=t:raise ValueError('Target changed, queue stopped')
                generate(bpy.context,queue)
                return 1.
            except Exception as exc:opt.message=str(exc)
    except Exception as exc:
        if t.animation_data:t.animation_data.action=prev
        t.location=initial_location
        sc.frame_start,sc.frame_end=old_range;sc.frame_set(saved)
        opt.message=str(exc);print('Kimodo Path:',exc)
    for area in bpy.context.screen.areas if bpy.context.screen else []:area.tag_redraw()
    return None

class KPD_Generate(Operator):
    bl_idname='kpd.generate';bl_label='Generate Along Path'
    def execute(self,c):
        try:generate(c)
        except Exception as exc:self.report({'ERROR'},str(exc));return {'CANCELLED'}
        return {'FINISHED'}

class KPD_Panel(Panel):
    bl_label="Motion Path";bl_idname="KPD_PT_path";bl_space_type='VIEW_3D';bl_region_type='UI';bl_category='Kimodo';bl_order=-5
    def draw(self,c):
        l=self.layout;o=c.scene.kpd;p=getattr(c.scene,'kimodo_bridge',None)
        if not p:l.label(text='Enable Kimodo Bridge first');return
        l.prop(p,'prompt',text='Prompt')
        dur=getattr(p,'duration_seconds',o.seconds)
        if o.timeline:l.label(text='Section timing overrides global seconds and prompt')
        elif hasattr(p,'duration_seconds'):l.prop(p,'duration_seconds',text='Seconds')
        else:l.prop(o,'seconds')
        l.prop(p,'target_armature',text='Target')
        l.prop(o,'z');l.prop(o,'floor_mesh')
        l.prop(o,'avoid',text='Plan jumps before generation')
        show_controls(l,c,o)
        if not sparse(o):l.prop(o,'corners')
        if o.avoid:
            l.prop(o,'clearance');l.prop(o,'margin');l.prop(o,'ramp')
        if sparse(o):
            if o.marker_curve and o.route==o.marker_curve:
                try:director(l,c,o,samples(o.route,2)[1])
                except ValueError as exc:l.label(text=str(exc))
            l.operator('kpd.scan',text='Build and preview waypoints')
            r=l.row();r.enabled=not job and not p.is_running and c.mode=='OBJECT'
            r.operator('kpd.generate',icon='PLAY');l.label(text=o.message)
            return
        l.prop(o,'tolerance')
        l.operator('kpd.draw',icon='GREASEPENCIL')
        l.prop(o,'route');l.prop(o,'reverse')
        if o.route:
            box=l.box()
            if o.avoid:
                box.prop(o,'snap')
                if o.snap:box.prop(o,'radius')
            else:box.label(text='Enable jump planning to snap')
            box.prop(o,'falloff')
            row=box.row();row.enabled=c.mode=='OBJECT' and not job and not p.is_running
            row.operator('kpd.edit',icon='EDITMODE_HLT')
            button(row,'handles','Bezier handles')
            if c.mode=='EDIT_CURVE':
                box.label(text='Subdivide to insert | X delete | V handles')
                box.label(text='Tab to finish, then Fit Path')
        if o.route and o.avoid:
            row=l.row();row.enabled=c.mode=='OBJECT' and not job
            row.operator('kpd.refit',icon='FILE_REFRESH')
        if o.route:
            try:
                length=samples(o.route,2)[1]
                director(l,c,o,length)
                if not o.timeline:l.label(text=f'{length:.2f} m   |   {length/dur:.2f} m/s average')
            except ValueError as exc:l.label(text=str(exc))
        r=l.row();r.enabled=bool(o.route and not p.is_running and not job and c.mode=='OBJECT')
        r.operator('kpd.generate',icon='PLAY')
        l.label(text=o.message)
classes=(KPD_Pin,KPD_ExportRoot,KPD_Section,KPD_Event,KPD_Take,KPD_Action,KPD_Settings,KPD_Scan,KPD_Refit,KPD_Draw,KPD_Edit,KPD_Generate,KPD_Panel)
def register():
    for cls in classes:bpy.utils.register_class(cls)
    bpy.types.Scene.kpd=PointerProperty(type=KPD_Settings)
    if attach_bridge() is not None:bpy.app.timers.register(attach_bridge,first_interval=1.,persistent=True)
def unregister():
    clear_overlay()
    detach_bridge()
    if job and job[4].poll() is None:job[4].terminate()
    if bpy.app.timers.is_registered(finish):bpy.app.timers.unregister(finish)
    if hasattr(bpy.context.scene,'kimodo_bridge') and job:bpy.context.scene.kimodo_bridge.is_running=False
    del bpy.types.Scene.kpd
    for cls in reversed(classes):bpy.utils.unregister_class(cls)
if __name__=='__main__':register()



