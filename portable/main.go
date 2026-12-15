// The publisher embeds a tar archive containing only approved runtime files.
package main

import (
	"embed"
	"fmt"
	"os"
	"os/exec"
	"path/filepath"
	"syscall"
)

//go:embed runtime.tar.gz
var archive embed.FS
var version string

func install(root string) (string, error) {
	dir := filepath.Join(root, version)
	launcher := filepath.Join(dir, "agora", "agora")
	if _, err := os.Stat(launcher); err == nil {
		return launcher, nil
	}
	if err := os.MkdirAll(root, 0700); err != nil {
		return "", err
	}
	stage, err := os.MkdirTemp(root, ".install-")
	if err != nil {
		return "", err
	}
	defer os.RemoveAll(stage)
	payload, err := archive.Open("runtime.tar.gz")
	if err != nil {
		return "", err
	}
	defer payload.Close()
	cmd := exec.Command("/usr/bin/tar", "-xzf", "-", "-C", stage)
	cmd.Stdin, cmd.Stderr = payload, os.Stderr
	if err := cmd.Run(); err != nil {
		return "", err
	}
	if err := os.Rename(stage, dir); err != nil {
		// Another process may have published this exact version first.
		if _, statErr := os.Stat(launcher); statErr != nil {
			return "", err
		}
	}
	return launcher, nil
}

func run() error {
	root := os.Getenv("AGORA_RUNTIME_HOME")
	if root == "" {
		home, err := os.UserHomeDir()
		if err != nil {
			return err
		}
		root = filepath.Join(home, ".local", "share", "agora", "runtimes")
	}
	root, err := filepath.Abs(root)
	if err != nil {
		return err
	}
	launcher, err := install(root)
	if err != nil {
		return err
	}
	return syscall.Exec(launcher, append([]string{launcher}, os.Args[1:]...), os.Environ())
}

func main() {
	if err := run(); err != nil {
		fmt.Fprintln(os.Stderr, "agora:", err)
		os.Exit(1)
	}
}
