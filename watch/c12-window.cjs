// Adapt the selected C12 window to the sidebar renderer’s input. Only its
// rendered node fields leave the Mac; CLI panel URLs and paths stay local.
function legacyPayload(window) {
  const workspaces = new Map(window.workspaces.map(ws => [ws.id, {
    kind: "workspace", id: ws.id, title: ws.title,
    panes: ws.areas.map(area => ({
      id: area.id, focused: area.focused, selectedSurfaceId: area.selected_panel_id,
      surfaces: area.panels.map(p => ({
        id: p.id, type: p.type, title: p.title, focused: p.focused,
        waiting: p.waiting, agoraObserver: p.agoraObserver, remoteCompute: p.remoteCompute, filePath: p.file_path,
      })),
    })),
  }]));
  const items = [];
  for (const pinned of [true, false]) {
    for (const group of window.workspace_groups.filter(g => !!g.is_pinned === pinned)) {
      items.push({ kind: "group", id: group.id, name: group.name,
        members: group.member_workspace_ids.map(id => workspaces.get(id)).filter(Boolean) });
    }
    for (const ws of window.workspaces.filter(w => !w.group_id && !!w.pinned === pinned)) items.push(workspaces.get(ws.id));
  }
  const theme = { muted: "#657B83", waiting: "#268BD2", accent: "#268BD2" };
  return {items, selectedId: window.selected_workspace_id, theme};
}

function windowGraph(window, model, d3, radial, edgeAvoidance) {
  const payload = window.sidebar_graph || legacyPayload(window);
  const theme = payload.theme;
  const {nodes, links} = model(payload, theme, d3);
  const clearance = n => n.r + (n.kind === "surface" ? 6 : 10) + Math.min(26, Math.min(n.label.length, 18) * 1.4);
  radial(nodes, clearance);
  for (const n of nodes) { n.x = n.targetX; n.y = n.targetY; }
  const charge = {group: -65, workspace: -35, pane: -22.5, surface: -10};
  const sim = d3.forceSimulation(nodes).stop()
    .force("link", d3.forceLink(links).id(n => n.id).strength(0.15)
      .distance(l => Math.hypot(l.target.targetX-l.source.targetX, l.target.targetY-l.source.targetY)))
    .force("charge", d3.forceManyBody().strength(n => charge[n.kind] ?? -10))
    .force("collide", d3.forceCollide().radius(clearance))
    .force("edges", edgeAvoidance(d3).links(links))
    .force("x", d3.forceX(n => n.targetX).strength(0.35))
    .force("y", d3.forceY(n => n.targetY).strength(0.35))
    .alphaDecay(0.035);
  sim.tick(300);
  const rgb = color => Number.parseInt(d3.color(color).formatHex().slice(1), 16);
  return {nodes: nodes.map(n => ({id: n.id, parent: n.parent ?? null, label: n.label, x: n.x, y: n.y, waiting: !!n.waiting,
    rgb: rgb(n.fillColor || (n.ring ? theme.accent : n.color))})),
    edges: links.map(l => ({source: l.source.id, target: l.target.id, rgb: rgb(l.color || theme.edge), width: l.width}))};
}
module.exports = {windowGraph};
