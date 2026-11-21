open Util
open Lwt.Infix
module O = Osh_parser
type session = { root:string; mutable cwd:string; mutable path:string list }
(* Package-manager tools come first: /usr/bin/python3, git, make and friends are
   xcrun shims that need Xcode paths the sandbox does not grant, so they only
   print "xcrun: error: unable to load libxcrun". *)
let default_path = ["/opt/homebrew/bin";"/usr/local/bin";"/usr/bin";"/bin"]
let session root = let root=canonical root in {root;cwd=root;path=default_path}
let sandbox_profile root scratch =
  (* The broker operates on a materialized workspace; its store and credentials
     are not readable by commands. OSH remains an interpreter, not a sandbox. *)
  let quote s = Yojson.Safe.to_string (`String s) in
  "(version 1)(allow default)(deny network*)" ^
  "(deny file-read-data (require-not (require-any " ^
  "(literal \"/\") " ^
  "(subpath \"/usr\") (subpath \"/bin\") (subpath \"/sbin\") " ^
  "(subpath \"/System/Library\") (subpath \"/System/Cryptexes\") " ^
  "(subpath \"/System/Volumes/Preboot\") (subpath \"/Library/Developer\") (subpath \"/opt/homebrew\") " ^
  "(literal \"/dev/null\") (literal \"/dev/urandom\") (subpath "^quote root^") (subpath "^quote scratch^"))))" ^
  "(deny file-write* (require-not (require-any (subpath "^quote root^") (subpath "^quote scratch^"))))"
let executable s name =
  let candidates = if String.contains name '/' then [if Filename.is_relative name then s.cwd/name else name]
    else List.map (fun p -> p/name) s.path in
  match List.find_opt (fun p -> try Unix.access p [Unix.X_OK]; (Unix.stat p).st_kind=Unix.S_REG with _ -> false) candidates with
  | Some p -> p | None -> fail "command not found: %s" name
let exec s ?(stdin="") (e:O.exec) =
  let prog = executable s e.executable in
  let scratch = s.root/".agora-tmp" in mkdir scratch;
  if not (Sys.file_exists "/usr/bin/sandbox-exec") then fail "this prototype requires macOS sandbox-exec for host commands";
  let env = [|"PATH="^String.concat ":" default_path;"HOME="^s.root;"TMPDIR="^scratch;"LANG=C.UTF-8";
               "GIT_CONFIG_NOSYSTEM=1";"GIT_CONFIG_GLOBAL=/dev/null";"GIT_TERMINAL_PROMPT=0";"GIT_ALLOW_PROTOCOL=file"|] in
  let profile = sandbox_profile s.root scratch in
  (* sh only installs resource limits and execs the argv OSH already parsed. *)
  Process.run ~group:true ~timeout:120. ~stdin ~env ~cwd:s.cwd "/usr/bin/sandbox-exec"
    ("-p"::profile::"/bin/sh"::"-c"::"ulimit -t 60; ulimit -f 65536; exec \"$@\""::"agora-exec"::prog::e.arguments) >>= fun r ->
  (match e.output with
   | None -> Lwt.return r
   | Some output ->
     let parts=Snapshot.path_parts output in
     let target=List.fold_left ( / ) s.cwd parts in
     let parent=canonical (Filename.dirname target) in
     if not (within ~root:s.root parent) then fail "redirection leaves workspace";
     if Sys.file_exists target && (Unix.lstat target).st_kind<>Unix.S_REG then fail "redirection requires a regular file";
     write target (r.stdout^r.stderr); Lwt.return {r with stdout="";stderr=""})
let eval s ?(stdin="") line =
  match O.Parser.parse_line line with
  | Error error -> Lwt.return Process.{code=2;stdout="";stderr="osh: "^error^"\n"}
  | Ok O.NoOp | Ok O.Quit -> Lwt.return Process.{code=0;stdout="";stderr=""}
  | Ok (O.ChangeDirectory dir) ->
    let path = canonical (if Filename.is_relative dir then s.cwd/dir else dir) in
    if not (within ~root:s.root path) then fail "working directory leaves workspace";
    s.cwd <- path;
    Lwt.return Process.{code=0;stdout="";stderr=""}
  | Ok (O.PathChange paths) ->
    s.path <- List.map (fun p -> if Filename.is_relative p then s.cwd/p else p) paths;
    Lwt.return Process.{code=0;stdout="";stderr=""}
  | Ok (O.Executable commands) ->
    Lwt_list.map_p (exec s ~stdin) commands >|= fun results ->
    Process.{code=List.fold_left (fun code r -> if r.code=0 then code else r.code) 0 results;
             stdout=String.concat "" (List.map (fun r -> r.Process.stdout) results);
             stderr=String.concat "" (List.map (fun r -> r.Process.stderr) results)}
let argv s ~stdin argv = match argv with
  | [] -> Lwt.return Process.{code=0;stdout="";stderr=""}
  | executable::arguments -> exec s ~stdin O.{executable;arguments;output=None}
