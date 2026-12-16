(* Durable mode: one long-lived Kykeon VM per participant, running its
   agent's interactive CLI as its node's diplomat (prompts/diplomat.md). The
   agent works its Market inbox itself with the guest's market-inbox
   command, over the VM's own network stack; its allow-list holds only its
   model route and that inbox. Nothing of the agent runs on the host.

   Each VM's terminal is a tmux session on the "agora" tmux server (one
   session per participant, named MARKET-NAME), so a viewer attaches read-only
   (`agora participant watch ID NAME --agent`) and closing the viewer leaves
   the agent running. The worker process that started the session watches
   it: maintenance restarts a worker whose session died, and the worker ends
   the session once Market says the market finished. *)
open Util
open Lwt.Infix

let socket = "agora"
(* the guest's terminal: fixed at boot (the guest gets no host resizes) *)
let rows = 40 and cols = 120

let enabled c = match Yojson.Safe.Util.member "mode" c with `String "durable" -> true | _ -> false
let session market participant = market^"-"^participant
let target market participant = "="^session market participant^":"

let tmux_path () =
  let dirs=String.split_on_char ':' (Option.value ~default:"" (Sys.getenv_opt "PATH"))@["/opt/homebrew/bin";"/usr/local/bin";"/usr/bin"] in
  match List.find_opt (fun d->d<>"" && Sys.file_exists(d/"tmux")) dirs with
  | Some d -> d/"tmux" | None -> fail "durable agents need tmux on the host (brew install tmux): each agent's terminal is a tmux session viewers attach to"
let tmux args = Process.run ~timeout:20. ~cwd:"/" (tmux_path()) ("-L"::socket::args)

(* The agent's CLI in interactive mode, told to read its instructions. *)
let interactive provider = match provider with
  | "claude" -> ["--dangerously-skip-permissions"]
  | "codex" -> ["--dangerously-bypass-approvals-and-sandbox"]
  | "grok" -> []
  | "muse" -> ["--yolo"]
  | "pi" -> ["--print";"--no-session"]
  | "gremlin" -> []
  | p -> fail "%s has no durable session" p

let replace_all s sub by =
  let n=String.length sub and b=Buffer.create (String.length s) in
  let rec go i = if i>String.length s-n then Buffer.add_string b (String.sub s i (String.length s-i))
    else if String.sub s i n=sub then (Buffer.add_string b by;go(i+n)) else (Buffer.add_char b s.[i];go(i+1)) in
  go 0;Buffer.contents b

let finished root market participant =
  Lwt.catch (fun ()->
    Market.http root market participant "GET" "/v1/status" "" >|= fun j ->
    let text=match Yojson.Safe.Util.member "status" j with `String s->s|_->"" in
    List.mem "finished: every agent, as leader, found no more tasks" (String.split_on_char '\n' text) &&
    Market.confirmed_finish root market)
    (fun _->Lwt.return false)

(* A VM that hangs at boot, or an agent that stops working its inbox, looks
   alive to tmux: its pane never dies. So the worker also looks at the
   inbox, the folder Market's node leaves requests in (one directory each,
   market/scripts/inbox-http.py; `claimed` marks the one an agent took).
   Stuck means: a request has waited [stall_after] without being taken, the
   session is older than that, and the agent isn't busy with a request it
   took itself (a claim from before this session, by a session that died,
   doesn't count). An idle agent has nothing waiting, so it's never touched.
   Returns how long the oldest request has waited. *)
let stall_after = 300.

let unattended ~now ~started inbox =
  let mtime f = try Some (Unix.stat f).Unix.st_mtime with Unix.Unix_error _ -> None in
  let deadline r = try float_of_string (String.trim (read (r/"deadline"))) with _ -> 0. in
  let names = try Array.to_list (Sys.readdir inbox) with Sys_error _ -> [] in
  let pending = List.filter (fun d -> let r = inbox/d in
      Sys.file_exists (r/"prompt.txt") && deadline r > now
      && not (List.exists (fun f -> Sys.file_exists (r/f)) ["expired";"reply.txt";"done"])) names in
  let mine r = match mtime (r/"claimed") with Some t -> t >= started | None -> false in
  if List.exists (fun d -> mine (inbox/d)) pending || now -. started <= stall_after then None else
  match List.filter_map (fun d -> mtime (inbox/d/"prompt.txt")) pending with
  | [] -> None
  | t :: ts -> let waited = now -. List.fold_left min t ts in
    if waited > stall_after then Some waited else None

let kill market participant = tmux ["kill-session";"-t";"="^session market participant] >|= fun _->()

let save_screen run market participant =
  tmux ["capture-pane";"-p";"-J";"-S";"-5000";"-t";target market participant] >|= fun r ->
  if r.code=0 && Sys.file_exists run then write (run/"console.log") r.stdout

let stop_all root market =
  let c=Resources.config root market in
  if not(enabled c) then Lwt.return_unit else
  Yojson.Safe.Util.to_list(field "participants" c) |>
  Lwt_list.iter_s (fun j ->
    let name=string(field "name" j) in
    save_screen (Resources.runtime root market/"participants"/name/"durable") market name >>= fun () ->
    kill market name)

(* Keep what the screen showed (with its scrollback) when a session ends,
   like a disposable turn's console.log; the rootfs goes. *)
let finish run provider market participant =
  save_screen run market participant >>= fun () ->
  kill market participant >|= fun () ->
  let rootfs=run/(provider^"-run.tar") in if Sys.file_exists rootfs then Sys.remove rootfs

let run root market participant =
  id participant;
  let c=Resources.config root market in
  if not(enabled c) then fail "%s is not a durable market" market;
  let member=match List.find_opt(fun j->string(field "name" j)=participant)
      (Yojson.Safe.Util.to_list(field "participants" c)) with Some j->j | None->fail "unknown participant" in
  let provider=canonical_agent (string(field "provider" member)) in
  let wait_seconds=if provider="gremlin" then "20" else "90" in
  let prompt="Read /home/agent/work/INSTRUCTIONS.md: it is your job, as "^participant^"'s diplomat. Follow it now, starting with: market-inbox wait "^wait_seconds in
  let monopoly = List.length (Yojson.Safe.Util.to_list (field "participants" c)) = 1 in
  let per_request = monopoly || provider = "pi" in
  let args = interactive provider @ (if per_request then [] else [prompt]) in
  let dir=Resources.runtime root market/"participants"/participant in
  let desk=dir/"desk" and run=dir/"durable" in
  (* a restart keeps the screen of the session before it, for why it died *)
  if Sys.file_exists (run/"console.log") then Unix.rename (run/"console.log") (dir/"durable-previous.log");
  List.iter (fun d->if Sys.file_exists d then rm_tree d;mkdir d) [desk;run];
  let template=read(Filename.dirname(Resources.controller())/(if per_request then "prompts/monopoly.md" else "prompts/diplomat.md")) in
  let template=replace_all template "{{WAIT_SECONDS}}" wait_seconds in
  let shared_ci = string (field "ci" c) <> "" in
  let template = if shared_ci then template ^ "\nIf a local checker runs out of guest memory, inspect the diff and submit the ready candidate with market-inbox done. State which checks could not run. The market has shared CI for submitted candidates.\n" else template in
  write (desk/"INSTRUCTIONS.md") (replace_all (replace_all template "{{AGENT}}" participant) "{{MARKET}}" market);
  let token=Market.net root market/".standalone"/participant/"token" in
  if not(Sys.file_exists token) then fail "%s has no inbox token: the market's nodes are not up" participant;
  let inbox=string(field "gateway" c)^":"^string_of_int(int(field "inbox_port" c)) in
  let argv=[string(field "kykeon" c)/"scripts/agent.sh";provider] @ Kykeon.browser_args root market participant provider @ (if per_request then ["--inbox-tui"]
    else if provider = "gremlin" then ["--env"; "AGORA_MARKET_RESIDENT=1"] else []) @ (if provider = "gremlin" && shared_ci then ["--env"; "AGORA_MARKET_SHARED_CI=1"] else []) @ ["--run-dir";run;"--workspace-dir";desk;
    "--market-database";string(field "gateway" c)^":"^string_of_int(int(field "rpc_port" c));
    "--market-token-file";Resources.runtime root market/"participants"/participant/"workspace-token";
    "--market-inbox";inbox;"--market-inbox-token-file";token;"--console";"raw";"--logs";"error";"--"] @ args in
  (* the session gets this worker's environment for what agent.sh reads, from
     a file: tmux keeps the arguments of the client that started its server,
     and a PATH there (it can hold /Applications/c12.app/Contents/...) made
     the server match a `pkill -f` aimed at C12's bundle (c12-install.sh) *)
  let env=run/"session.env" in
  write env (String.concat "" (List.filter_map (fun k->Option.map (fun v->"export "^k^"="^Filename.quote v^"\n") (Sys.getenv_opt k))
      ["PATH";"HOME";"USER";"LANG";"TMPDIR";"AGORA_HOME";"AGORA_COMPUTE_HVT";"KYKEON_GATEWAY";"KYKEON_BROKER_HOME";"KYKEON_SWITCH";"KYKEON_PI_PROVIDER";"KYKEON_PI_MODEL";"MINI_SOMA_TRUST";"BROKER_PORT";"KYKEON_CLAUDE_PLAN";
       "KYKEON_HVT";"KYKEON_AGENT_MEMORY_MIB";"KYKEON_BUILD_MEMORY_MIB";"BROWSER_MEMORY_MIB";"BROWSER_PUBLIC_WEB";"BROWSER_HOST_ACCESS";
       "KYKEON_VMNET";"BROWSER_IMAGE";"BROWSER_ROOTFS";"KYKEON_BROWSER_REPO";"KYKEON_BROWSER_SUBNET";"SOLO5_VMNET_POOL_SIZE";"SOLO5_VMNET_POOL_DIR"]));
  let target_env=Resources.placement_env c |> List.map(fun(k,v)->"export "^k^"="^Filename.quote v^" && ") |> String.concat "" in
  let command="export AGORA_PLACEMENT_FILE="^Filename.quote(dir/"placement.json")^" && . "^Filename.quote env^" && "^target_env^"exec sh "^String.concat " " (List.map Filename.quote argv) in
  kill market participant >>= fun () ->
  tmux (["new-session";"-d";"-s";session market participant;"-x";string_of_int cols;"-y";string_of_int rows;"-c";run]
        @ [command;";";"set-option";"-t";target market participant;"status";"off";
                 ";";"set-option";"-w";"-t";target market participant;"remain-on-exit";"on";
                 ";";"set-option";"-w";"-t";target market participant;"window-size";"manual"]) >>= fun r ->
  if r.code<>0 then fail "could not start %s's session: %s" participant (String.trim(r.stderr^r.stdout));
  (* market stop and maintenance send SIGTERM to this worker's group; the
     tmux server is outside it, so end the session here *)
  let stop _ = ignore(Unix.system(Filename.quote(tmux_path())^" -L "^socket^" kill-session -t "^Filename.quote("="^session market participant)^" 2>/dev/null"));exit 143 in
  let handlers=[Lwt_unix.on_signal Sys.sigterm stop;Lwt_unix.on_signal Sys.sigint stop] in
  let started=ref(now()) in
  let inbox=Market.net root market/".standalone"/participant/"inbox" in
  let rec watch last finished_at =
    Lwt_unix.sleep 3. >>= fun () ->
    tmux ["display-message";"-p";"-t";target market participant;"#{pane_dead} #{pane_dead_status}"] >>= fun r ->
    if r.code<>0 then fail "%s's session is gone (killed outside Agora)" participant else
    match String.split_on_char ' ' (String.trim r.stdout) with
    | "1"::code ->
      finish run provider market participant >>= fun () ->
      fail "%s's VM exited (status %s); maintenance restarts its session" participant (String.concat "" code)
    | _ ->
      match finished_at with
      | Some t when now() -. t > 60. ->
        (* a minute for the agent to see that the market finished *)
        finish run provider market participant >|= fun () -> ["finished"]
      | Some _ -> watch last finished_at
      | None when now() -. last < 15. -> watch last None
      | None -> finished root market participant >>= fun f ->
        if f then watch (now()) (Some(now())) else begin
        (match Resources.placement root market participant with
         | Some j when Yojson.Safe.Util.member "state" j = `String "waiting" -> started:=now()
         | _ -> ());
        match unattended ~now:(now()) ~started:!started inbox with
        | Some waited ->
          finish run provider market participant >>= fun () ->
          fail "%s took none of its inbox requests (the oldest waited %.0fs): it is stuck; maintenance restarts its session" participant waited
        | None -> watch (now()) None end in
  Lwt.finalize (fun ()->watch (now()) None) (fun ()->List.iter Lwt_unix.disable_signal_handler handlers;Lwt.return_unit)

(* A viewer: the participant's terminal, read-only, for as long as the
   viewer runs (it waits for the session when there is none). *)
let attach root market participant =
  id participant;
  let c=Resources.config root market in
  if not(enabled c) then begin
    let members = Yojson.Safe.Util.to_list (field "participants" c) in
    match List.find_opt (fun m -> string (field "name" m) = participant) members with
    | Some m when List.mem (string (field "provider" m)) ["codex";"claude"] ->
      let script = Filename.dirname (Resources.controller ())/"scripts"/"watch-chat" in
      let dir = Resources.runtime root market/"participants"/participant in
      Unix.execvp "python3" [|"python3";script;dir;string (field "provider" m)|]
    | _ -> Lwt.return ["logs"]
  end else if List.exists (fun m -> string(field "name" m)=participant &&
      canonical_agent (string(field "provider" m))="gremlin")
      (Yojson.Safe.Util.to_list(field "participants" c)) then
    let script=Filename.dirname(Resources.controller())/"scripts"/"watch-durable-gremlin" in
    let dir=Resources.runtime root market/"participants"/participant in
    Unix.execvp "python3" [|"python3";script;dir;tmux_path();session market participant|]
  else
  let say s=print_string s;flush stdout in
  let rec loop waiting =
    if not(Sys.file_exists(Resources.runtime root market)) then fail "%s was torn down: there is nothing more to show" market;
    tmux ["has-session";"-t";"="^session market participant] >>= fun r ->
    if r.code=0 then begin
      let t=tmux_path() in
      let pid=Unix.create_process t [|t;"-L";socket;"attach-session";"-r";"-t";"="^session market participant|]
          Unix.stdin Unix.stdout Unix.stderr in
      Lwt_unix.waitpid [] pid >>= fun _ ->
      say ("\n[agora] "^participant^"'s session ended; waiting for its next one\n");
      Lwt_unix.sleep 2. >>= fun () -> loop true
    end else begin
      if not waiting then say ("[agora] waiting for "^participant^"'s session (durable agent, read-only view)\n");
      Lwt_unix.sleep 2. >>= fun () -> loop true
    end in
  loop false
