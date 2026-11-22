open Util
open Lwt.Infix
module DB = Irmin_fs_unix.KV.Make (Irmin.Contents.String)
let info message () = DB.Info.v ~author:"Agora" ~message (Int64.of_float (now ()))
let with_branch root branch f =
  mkdir root;
  DB.Repo.v (Irmin_fs.config (root/"irmin")) >>= fun repo ->
  Lwt.finalize (fun () -> DB.of_branch repo branch >>= f) (fun () -> DB.Repo.close repo)
let branch market participant = id market; id participant; "workspace-" ^ hex market ^ "-" ^ hex participant
let head t = DB.Head.find t >|= function None -> "" | Some c -> Irmin.Type.to_string DB.Hash.t (DB.Commit.hash c)
let get root key = with_branch root "controller" (fun t -> DB.find t key)
let set root key value = with_branch root "controller" (fun t -> DB.set_exn t key value ~info:(info "controller update"))
let list root key = with_branch root "controller" (fun t -> DB.list t key >|= List.map fst)
let workspace_set root market participant ~message entries =
  Snapshot.validate entries;
  with_branch root (branch market participant) (fun t ->
    Lwt_list.fold_left_s (fun tree (e:Snapshot.entry) ->
      let kind,key = match e.data with Some _ -> "file",("files"::Snapshot.path_parts e.path)
        | None -> "directory",["directories";hex e.path] in
      DB.Tree.add tree key (Wire.encode [e.path;string_of_int e.mode;kind;Option.value ~default:"" e.data]))
      (DB.Tree.empty ()) entries >>= fun tree ->
    (* A command/checkpoint is still evidence when its files did not change. *)
    DB.set_tree_exn t [] tree ~allow_empty:true ~info:(info message) >>= fun () -> head t)
let workspace_get root market participant =
  with_branch root (branch market participant) (fun t ->
    let rec walk prefix = DB.list t prefix >>= fun children ->
      Lwt_list.fold_left_s (fun acc (name, _) ->
        let key = prefix@[name] in DB.find t key >>= function
        | Some value -> Lwt.return (value::acc)
        | None -> walk key >|= fun rest -> rest@acc) [] children in
    walk [] >>= fun encoded ->
    let entries = List.map (fun x -> match Wire.decode x with
      | [path;mode;kind;data] -> Snapshot.{path;mode=int_of_string mode;data=(if kind="file" then Some data else None)}
      | _ -> fail "corrupt Irmin workspace entry") encoded in
    Snapshot.validate entries; head t >|= fun h -> h,List.sort (fun a b -> String.compare a.Snapshot.path b.path) entries)
let history root market participant =
  with_branch root (branch market participant) (fun t -> DB.Head.find t >>= function
    | None -> Lwt.return []
    | Some first ->
      let rec go seen = function
        | [] -> Lwt.return (List.rev seen)
        | _ when List.length seen >= 100 -> Lwt.return (List.rev seen)
        | c::rest ->
          let hash = Irmin.Type.to_string DB.Hash.t (DB.Commit.hash c) in
          if List.exists (fun (h,_) -> h=hash) seen then go seen rest else
          let message = DB.Info.message (DB.Commit.info c) in
          Lwt_list.filter_map_s (DB.Commit.of_hash (DB.repo t)) (DB.Commit.parents c) >>= fun parents ->
          go ((hash,message)::seen) (parents@rest) in go [] [first])
(* A torn-down market: its registry entries go from the controller branch
   (an append-only commit), and its participants' workspace branches go. *)
let forget root market =
  with_branch root "controller" (fun t ->
    DB.remove_exn t ["markets";market] ~info:(info ("teardown "^market)) >>= fun () ->
    DB.remove_exn t ["turns";market] ~info:(info ("teardown "^market))) >>= fun () ->
  DB.Repo.v (Irmin_fs.config (root/"irmin")) >>= fun repo ->
  Lwt.finalize (fun () ->
    let prefix = "workspace-" ^ hex market ^ "-" in
    DB.Branch.list repo >>= fun branches ->
    let mine = List.filter (String.starts_with ~prefix) branches in
    Lwt_list.iter_s (DB.Branch.remove repo) mine >|= fun () -> List.length mine)
    (fun () -> DB.Repo.close repo)
