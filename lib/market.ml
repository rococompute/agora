open Util
open Lwt.Infix
let run root market = Resources.runtime root market
let net root market = run root market/"net"
let participant_pairs xs = List.map(fun x -> match String.split_on_char '=' x with
  | [name;provider] -> id name;
    let provider = canonical_agent provider in
    if String.length name>32 then fail "participant names are limited to 32 characters";
    if not(List.mem provider ["claude";"codex";"grok";"muse";"pi";"opencode";"gremlin";"sh"]) then fail "unknown provider: %s" provider;
    name,provider | _->fail "participant must be name=provider") xs
let rendered_plans : (string, float) Hashtbl.t = Hashtbl.create 16
let render_plan ?(force=false) root market =
  let c=Resources.config root market and dir=run root market in
  let path=dir/"plan.md" in
  if not force && Sys.file_exists path && now() -. Option.value ~default:0. (Hashtbl.find_opt rendered_plans path) < 10.
  then Lwt.return_unit else
  Process.checked ~timeout:20. ~cwd:dir "sh"
    [string(field "engine" c)/"integrations/cmux/market-cmux";"render-plan";net root market;
     "--goal";dir/"GOAL.md";"--output";path] >|= fun _->Hashtbl.replace rendered_plans path (now())
(* Market's genesis param finish: "1" when the market ends once every
   leader finds no more tasks, "0" when it runs until stopped. *)
let finishes root market =
  let c=Resources.config root market in
  match Yojson.Safe.Util.to_list(field "participants" c) with
  | first::_ ->
    let genesis=json(read(net root market/string(field "name" first)/"genesis.json")) in
    (match Yojson.Safe.Util.(genesis |> member "params" |> member "finish") with
     | `String "1" | `Int 1 -> "1" | _ -> "0")
  | [] -> fail "market has no participants"
let prepare root market engine kykeon repo goal ci finish mode target pairs =
  id market;
  if not(List.mem finish ["0";"1"]) then fail "finish must be 0 or 1";
  let engine=canonical (Resources.engine_path engine) and kykeon=canonical kykeon and repo=canonical repo and goal=canonical goal in
  let participants=participant_pairs pairs in
  if participants=[] then fail "Market requires at least one participant";
  if not(List.mem mode ["durable";"disposable"]) then fail "unknown agent mode: %s" mode;
  if mode="durable" then List.iter (fun (_,provider)->
    if not(List.mem provider ["claude";"codex";"grok";"muse";"pi";"gremlin"]) then
      fail "%s requires --disposable-agents; persistent sessions support claude, codex, grok, muse, pi, and gremlin" provider) participants;
  let names=List.map fst participants in
  if List.length(List.sort_uniq String.compare names)<>List.length names then fail "duplicate participant name";
  let dir=run root market in
  if Sys.file_exists dir then fail "market runtime already exists; choose a new id";
  (if target="auto" then Lwt.return "" else
    Process.checked ~cwd:root (Filename.dirname(Resources.controller())/"scripts/compute-hvt")
      ["--check-host";target]) >>= fun _ ->
  mkdir dir;
  let node= engine/"main.exe" in
  if not(Sys.file_exists node && Sys.file_exists(kykeon/"unikernel/dist/agent.hvt")) then fail "build Market and Kykeon first";
  let source=dir/"seed" in
  Process.checked ~cwd:dir "git" ["clone";"--no-hardlinks";"--quiet";repo;source] >>= fun _ ->
  Process.checked ~cwd:source "git" ["rev-parse";"HEAD"] >>= fun commit ->
  let entries=Snapshot.read_directory ~exclude:[".git"] source in
  if List.exists(fun e->String.starts_with ~prefix:".agora-worker" e.Snapshot.path) entries then fail ".agora-worker is reserved for Agora transport";
  write (dir/"GOAL.md") (read goal);
  let gateway=Option.value ~default:"192.168.105.1" (Sys.getenv_opt "KYKEON_GATEWAY") in
  let selected=Resources.ports root 2 in
  let rpc,inbox=match selected with [a;b]->a,b|_->assert false in
  let base=Resources.base_port root (List.length participants) in
  write(dir/"ports.json") (json_text(`Assoc["base",`Int base;"count",`Int(List.length participants);
    "extra",`List(List.map(fun p->`Int p) selected)]));
  let env=Process.environment["MARKET",node] in
  Process.checked ~env ~cwd:dir "sh" [engine/"integrations/standalone/market-standalone";"init";net root market;
    "--repo";"project="^source;"--agents";String.concat " " (List.map fst participants);
    "--base-port";string_of_int base;"--block-ms";"1000";"--param";"finish="^finish;"--param";"max_merges=1";
    "--param";"term_blocks=3600";"--param";"stall_blocks=1800";"--param";"attest_window=3600"] >>= fun _ ->
  Lwt_list.iter_s(fun (name,_) ->
    mkdir(dir/"participants"/name);
    let token=random_token() in write(dir/"participants"/name/"workspace-token") token;
    Store.workspace_set root market name ~message:("initial source "^String.trim commit) entries >|= fun _->()) participants >>= fun () ->
  let caps=List.map(fun(name,_)->`Assoc["name",str name;"sha256",str(sha(read(dir/"participants"/name/"workspace-token")))]) participants in
  write(dir/"capabilities.json") (json_text(`List caps));
  let helper=Resources.host() in
  let queue = Filename.dirname (Resources.controller())/"scripts/threads/ci_queue.py" in
  write(dir/"ci-runner") ("#!/bin/sh\nset -eu\n[ \"$#\" -eq 3 ] || exit 2\nexport AGORA_HOME="^Filename.quote root^
    "\nexec python3 "^Filename.quote queue^" "^Filename.quote helper^" check "^Filename.quote kykeon^
    " \"$2\" \"$3\" "^Filename.quote(dir/"verification")^"\n");
  Unix.chmod(dir/"ci-runner") 0o755;
  let launch=`Assoc["targetHost",str target;"mode",str mode;"engine",str engine;"kykeon",str kykeon;"node",str node;"gateway",str gateway;
    "rpc_port",`Int rpc;"inbox_port",`Int inbox;"ci",str ci;"repo",str repo;"goal",str goal;"source_commit",str(String.trim commit);
    "participants",`List(List.map(fun(name,provider)->`Assoc["name",str name;"provider",str provider]) participants)] in
  write(dir/"launch.json") (json_text launch);
  render_plan root market >|= fun () -> [String.trim commit]
(* The state machine sets this bit after every roster member has voted
   finish as leader. Older node binaries print the same decision in the
   canonical status footer, directly before the pool and checkout lines. *)
let confirmed_finish ?(all=false) root market =
  let members = Yojson.Safe.Util.to_list (field "participants" (Resources.config root market)) in
  let confirms = if all then List.for_all else List.exists in
  finishes root market = "1" && confirms (fun member ->
    let home = net root market/string (field "name" member) in
    try
      let status = json (read (home/"status.json")) and genesis = json (read (home/"genesis.json")) in
      field "chain_id" status = field "chain_id" genesis &&
      (match Yojson.Safe.Util.member "finished" status with
       | `Bool value -> value
       | `Null ->
           let lines = String.split_on_char '\n' (read (home/"status.txt")) in
           let footer = List.rev lines |> List.filter (fun line -> line <> "" && not (String.starts_with ~prefix:"checkout " line)) in
           (match footer with pool :: marker :: _ -> String.starts_with ~prefix:"pool " pool &&
               marker = "finished: every agent, as leader, found no more tasks" | _ -> false)
       | _ -> false)
    with Sys_error _ | Yojson.Json_error _ | Error _ -> false) members

let node_args root market =
  let c=Resources.config root market and dir=run root market in
  let ci=string(field "ci" c) in
  ["--goal";dir/"GOAL.md";"--bid-window";"120";"--listen";"127.0.0.1";
    "--deny";"GOAL.md";"--deny";".agora-worker";"--max-llm-calls";(if finishes root market = "0" then "unlimited" else "50")] @
    (if ci="" then [] else ["--ci-repo";"project";ci;"--ci-sandbox";dir/"ci-runner"])
let start root market =
  let c=Resources.config root market and dir=run root market in
  let engine=string(field "engine" c) in
  (* Standalone still owns setup. The wrapper adds exit receipts without
     changing Market's code, node arguments, keys, chain or inbox protocol. *)
  let wrapper=dir/"node-launcher" in
  write wrapper ("#!/bin/sh\nexec "^Filename.quote(Resources.host())^" managed-node "^
    Filename.quote root^" "^Filename.quote market^" \"$@\"\n");Unix.chmod wrapper 0o700;
  (* Durable agents reach the inbox from their VMs, at the vmnet gateway:
     it listens on every address (each agent's token sees only its own
     inbox), and the VMs' allow-lists hold only that address and port. *)
  let port=string_of_int(int(field "inbox_port" c)) in
  let inbox=match Yojson.Safe.Util.member "mode" c with
    | `String "durable" -> ["--inbox";"0.0.0.0:"^port;"--url";"http://"^string(field "gateway" c)^":"^port]
    | _ -> ["--inbox";"127.0.0.1:"^port] in
  let args=[engine/"integrations/standalone/market-standalone";"up";net root market]@inbox@["--"] @ node_args root market in
  Process.checked ~timeout:60. ~env:(Process.environment(("MARKET",wrapper)::Resources.placement_env c)) ~cwd:dir "sh" args >>= fun output ->
  let names=Yojson.Safe.Util.to_list(field "participants" c) |> List.map(fun j->string(field "name" j)) in
  (* On a restart standalone's existing logs can satisfy its readiness grep
     before the new wrappers run. Wait for this generation's live receipts. *)
  let rec registered fuel =
    if List.for_all(fun name->let path=Resources.process_path root market ("node-"^name) in
      Sys.file_exists path && Resources.owner_alive(json(read path))) names then Lwt.return output
    else if fuel=0 then Lwt.fail(Error "coordinator supervisors did not start; inspect node logs")
    else Lwt_unix.sleep 0.05 >>= fun ()->registered(fuel-1) in
  registered 200
let stop root market =
  let c=Resources.config root market in
  Process.checked ~timeout:40. ~env:(Process.environment["MARKET",string(field "node" c)]) ~cwd:(run root market)
    "sh" [string(field "engine" c)/"integrations/standalone/market-standalone";"down";net root market]
let observe root market =
  let c=Resources.config root market in
  Process.checked ~cwd:(run root market) "python3"
    [string(field "engine" c)/"integrations/cmux/events.py";net root market;"--state";".agora";
     "--status-view";"--status-output";run root market/"observed-status.txt"] >|= fun output ->
  let j=json output in
  let state=string(field "state" j) in
  let file=field "file" j in
  let text=match file with `String p when Sys.file_exists p->read p|_->"" in
  [state;text]
let http root market participant method_ path body =
  let c=Resources.config root market in
  let token=String.trim(read(net root market/".standalone"/participant/"token")) in
  let url="http://127.0.0.1:"^string_of_int(int(field "inbox_port" c))^path in
  Process.run ~timeout:65. ~stdin:body ~cwd:(run root market) "curl"
    (["--silent";"--show-error";"--fail-with-body";"--max-time";"60";"-H";"Authorization: Bearer "^token;
      "-H";"Content-Type: application/json";"-X";method_] @ (if method_="POST" then ["--data-binary";"@-"] else []) @ [url]) >>= fun r ->
  if r.code<>0 then Lwt.fail(Error("Market inbox request failed: "^r.stderr^r.stdout)) else Lwt.return(json r.stdout)
let wait root market participant =
  (* Only one Agora worker holds this participant's worker lease. Recover a
     claimed, still-open request even if it died before recording the GET. *)
  http root market participant "GET" "/v1/list" "" >>= fun listing ->
  let claimed=Yojson.Safe.Util.to_list(field "requests" listing) |> List.find_opt(fun j->field "taken" j=`Bool true) in
  (match claimed with
   | Some j->http root market participant "GET" ("/v1/request/"^string(field "id" j)) ""
   | None->http root market participant "GET" "/v1/wait?seconds=1" "") >|= fun j ->
  match field "id" j with `Null->[]|`String rid ->
    write(run root market/"participants"/participant/"request.json") (json_text j);
    [rid;string(field "kind" j);string(field "prompt" j)]|_->fail "invalid request id"
let request_workspace root market participant rid =
  id participant;
  if rid="" || not(String.for_all(fun c -> (c>='0' && c<='9') || (c>='a' && c<='f') || c='-') rid) then fail "invalid request id";
  let request=net root market/".standalone"/participant/"inbox"/rid in
  if not(Sys.file_exists(request/"prompt.txt")) then fail "request expired";
  let kind=String.trim(read(request/"kind")) in
  let dir=run root market/"participants"/participant in
  let active=dir/"active-request" in
  let work=Workspaces.worktree root market participant in
  if Sys.file_exists active && String.trim(read active)=rid &&
     Sys.file_exists(dir/"base") && Sys.file_exists(work/".git") then
    Store.workspace_get root market participant >|= fun (_,entries)->Workspaces.replace_worktree work entries
  else
  let source=if kind="patch" then canonical(String.trim(read(request/"worktree")))
    else net root market/participant/"repos/project" in
  let entries=Snapshot.read_directory ~exclude:[".git"] source in
  if Sys.file_exists work then rm_tree work;
  Snapshot.materialize work entries;
  Process.checked ~cwd:work "git" ["init";"--quiet"] >>= fun _ ->
  Process.checked ~cwd:work "git" ["add";"-A"] >>= fun _ ->
  Process.checked ~cwd:work "git" ["-c";"user.name=Agora";"-c";"user.email=agora@localhost";"-c";"commit.gpgsign=false";
    "commit";"--allow-empty";"--quiet";"-m";"Market request base"] >>= fun _ ->
  Process.checked ~cwd:work "git" ["rev-parse";"HEAD"] >>= fun base ->
  write(run root market/"participants"/participant/"base") (String.trim base);
  let prompt=read(request/"prompt.txt") in
  let transport="\n\nAGORA DELIVERY: You are running inside Kykeon. Your project is /home/agent/work. "^
    "Do not perform the HTTP delivery steps above; Agora handles them. Everything runs inside this unikernel and "^
    "nothing runs on a host: programs it lacks, such as python3 and node, are not available. Use its shell and "^
    "tools (sh, grep, sed, find, jj, ...) and your own file tools. "^
    "For UI testing with an assigned preview, run browser for the CDP WebSocket endpoint. "^
    "Connect from this guest and open $BROWSER_PREVIEW_URL in a page target. "^
    (if kind="patch" then "Edit the actual files, run checks if available, and write JSON {\"title\":\"...\",\"note\":\"...\"} "^
       "(to skip instead, e.g. when the change is already present, leave the files unchanged and give the reason as note) "
     else "Inspect the files as needed and write exactly the JSON answer requested above ")^
    "to .agora-worker/reply.json. Do not commit, push or alter .git. Do not include Markdown fences.\n" in
  let entries=entries@[Snapshot.{path=".agora-worker";mode=0o700;data=None};
    Snapshot.{path=".agora-worker/request.md";mode=0o600;data=Some(prompt^transport)}] in
  Workspaces.reset root market participant entries ("Market request "^rid) >|= fun _ -> write active rid
(* The inbox's 404 for a request that is gone: answered already, or expired
   while the guest worked and the node moved on. *)
let gone why =
  let has needle=let n=String.length needle in
    let rec loop i=i+n<=String.length why && (String.sub why i n=needle || loop(i+1)) in loop 0 in
  has "returned error: 404" && has "it was answered, or it expired"
let rec submit root market participant rid kind =
  (* A slow turn can outlive its request. Its result is then moot, not a
     failure: report it and let the worker wait for the next request. *)
  Lwt.catch (fun ()->deliver root market participant rid kind) (function
    | Error why when gone why ->
      prerr_endline ("agora: request "^rid^" was answered or expired before this result was submitted; dropping it and waiting for the next request");
      Lwt.return_unit
    | e -> Lwt.fail e)
and deliver root market participant rid kind =
  Store.workspace_get root market participant >>= fun (_,entries) ->
  let reply=match List.find_opt(fun e->e.Snapshot.path=".agora-worker/reply.json") entries with
    | Some {data=Some data;_} -> json data | _->fail "guest did not write its request reply" in
  ignore(Yojson.Safe.Util.to_assoc reply);
  if kind="answer" then http root market participant "POST" ("/v1/reply/"^rid) (json_text reply) >|= fun _ -> () else
  let work=Workspaces.worktree root market participant in
  Workspaces.replace_worktree work entries;
  Process.checked ~cwd:work "git" ["add";"-A";"--";".";":(exclude).agora-worker"] >>= fun _ ->
  let base=String.trim(read(run root market/"participants"/participant/"base")) in
  Process.checked ~cwd:work "git" ["diff";"--cached";base;"--";".";":(exclude).agora-worker"] >>= fun diff ->
  (* No change is Market's "I won't bid" (e.g. the work already merged): skip
     the request, as a native agent would, and keep the worker running. *)
  if String.trim diff="" then begin
    let why=match Yojson.Safe.Util.member "note" reply with
      | `String s when String.trim s<>"" -> s | _ -> "no change needed" in
    http root market participant "POST" ("/v1/skip/"^rid) (json_text(`Assoc["why",str why])) >|= fun _ -> ()
  end else
  let text key=match Yojson.Safe.Util.member key reply with `String s -> String.trim s | _ -> "" in
  let title=text "title" in
  (* Market needs a one-line note with a patch. A reply that left it out
     still made the change: name it by its title, else by the files it
     changes, rather than failing the request and stopping the worker. *)
  (match text "note" with
   | "" when title<>"" -> Lwt.return title
   | "" ->
     Process.checked ~cwd:work "git" ["diff";"--cached";"--name-only";base;"--";".";":(exclude).agora-worker"] >|= fun names ->
     "changed "^String.concat ", " (List.filter((<>) "") (String.split_on_char '\n' (String.trim names)))
   | note -> Lwt.return note) >>= fun note ->
  let body=`Assoc["title",str title;"note",str note;"diff",str diff] in
  http root market participant "POST" ("/v1/done/"^rid) (json_text body) >|= fun _ -> ()
