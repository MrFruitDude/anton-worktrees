package main

import (
	"fmt"
	"io"
	"os"
	"syscall"
	"unsafe"
)

func transfer(clone bool, source, target string) (err error) {
	input, err := os.Open(source)
	if err != nil {
		return err
	}
	defer input.Close()
	info, err := input.Stat()
	if err != nil {
		return err
	}
	output, err := os.OpenFile(target, os.O_WRONLY|os.O_CREATE|os.O_EXCL, 0600)
	if err != nil {
		return err
	}
	defer func() {
		closeErr := output.Close()
		if err == nil {
			err = closeErr
		}
	}()
	if clone {
		const ficlone = 0x40049409
		if _, _, code := syscall.Syscall(syscall.SYS_IOCTL, output.Fd(), ficlone, input.Fd()); code != 0 {
			return code
		}
	} else {
		// Narrow to Reader and Writer to avoid File.WriteTo/ReadFrom kernel offload.
		reader := struct{ io.Reader }{input}
		writer := struct{ io.Writer }{output}
		if _, err := io.CopyBuffer(writer, reader, make([]byte, 65536)); err != nil {
			return err
		}
	}
	if err := output.Chmod(info.Mode().Perm()); err != nil {
		return err
	}
	const utimeOmit = (1 << 30) - 2
	times := [2]syscall.Timespec{{Nsec: utimeOmit}, syscall.NsecToTimespec(info.ModTime().UnixNano())}
	if _, _, code := syscall.Syscall6(syscall.SYS_UTIMENSAT, output.Fd(), 0, uintptr(unsafe.Pointer(&times)), 0, 0, 0); code != 0 {
		return code
	}
	return output.Sync()
}

func run(args []string) error {
	for index := 1; index < len(args); index += 2 {
		if err := transfer(args[0] == "clone", args[index], args[index+1]); err != nil {
			return fmt.Errorf("%s: %w", args[index], err)
		}
	}
	counters, err := os.ReadFile("/proc/self/io")
	if err != nil {
		return err
	}
	_, err = os.Stdout.Write(counters)
	return err
}

func main() {
	args := os.Args[1:]
	if len(args) < 3 || len(args)%2 == 0 || (args[0] != "clone" && args[0] != "copy") {
		os.Exit(2)
	}
	if err := run(args); err != nil {
		fmt.Fprintln(os.Stderr, err)
		os.Exit(1)
	}
}
