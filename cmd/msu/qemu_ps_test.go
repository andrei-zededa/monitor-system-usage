package main

import (
	"reflect"
	"testing"
)

func TestIsQEMUCmdline(t *testing.T) {
	for cmd, want := range map[string]bool{
		"/usr/lib/xen/bin/qemu-system-x86_64 -name guest=app1 -machine q35": true, // EVE-OS, KVM hypervisor
		"qemu-system-aarch64 -M virt":                                       true,
		"/usr/libexec/qemu-kvm -name guest=eve-kube-app_ubuntu -S":          true, // KubeVirt / EVE-K
		"qemu-kvm -name x": true,
		"/usr/bin/virt-launcher --qemu-timeout 300s --name ubuntu": false,
		"/usr/sbin/virtqemud -f /var/run/libvirt/virtqemud.conf":   false,
		"/usr/bin/qemu-kvm-helper":                                 false,
		"[kvm-pit/71]":                                             false,
		"":                                                         false,
	} {
		if got := isQEMUCmdline(cmd); got != want {
			t.Errorf("isQEMUCmdline(%q) = %v, want %v", cmd, got, want)
		}
	}
}

func TestParseQemuVhostFromPs(t *testing.T) {
	// EVE-OS with the KVM hypervisor on a kernel that runs the vhost workers
	// as kernel threads: everything carries the host PID of QEMU.
	eveKVM := []string{
		"USER PID %CPU %MEM VSZ RSS TTY STAT START TIME COMMAND",
		"root 575 1.0 0.5 100 100 ? Sl 10:00 0:07 /usr/lib/xen/bin/qemu-system-x86_64 -name guest=small",
		"root 5756 9.0 5.5 100 100 ? Sl 10:00 3:53 /usr/lib/xen/bin/qemu-system-x86_64 -name guest=big",
		"root 5781 2.0 0.0 0 0 ? S 10:00 1:02 [vhost-5756]",
		"root 5790 0.0 0.0 0 0 ? S 10:00 0:00 [kvm-pit/5756]",
		"root 580 0.0 0.0 0 0 ? S 10:00 0:03 [vhost-575]",
		"root 61 0.0 0.0 0 0 ? I 09:00 0:01 [kworker/57:1]",
	}
	want := map[string]float64{
		"qemu PID 575":          7,
		"qemu PID 5756":         233,
		"vhost-5756 PID 5781":   62,
		"kvm-pit/5756 PID 5790": 0,
		"vhost-575 PID 580":     3,
	}
	if got := parseQemuVhostFromPs(eveKVM); !reflect.DeepEqual(got, want) {
		t.Errorf("EVE-KVM: got %v, want %v", got, want)
	}

	// EVE-K: QEMU is qemu-kvm in a pod. Its kvm-pit thread is named after
	// the PID inside the pod, which ps cannot relate to the process.
	eveK := []string{
		"root 3558 0.1 0.4 100 100 ? Sl 10:00 0:02 /usr/bin/virt-launcher --qemu-timeout 300s --name ubuntu",
		"107 3752 6.0 9.9 100 100 ? Sl 10:00 12:34:56 /usr/libexec/qemu-kvm -name guest=eve-kube-app_ubuntu,debug-threads=on -S",
		"root 3795 0.0 0.0 0 0 ? S 10:00 0:00 [kvm-pit/71]",
		"root 500 0.0 0.0 0 0 ? I 09:00 0:01 [kworker/71:0]",
	}
	want = map[string]float64{"qemu PID 3752": 12*3600 + 34*60 + 56}
	if got := parseQemuVhostFromPs(eveK); !reflect.DeepEqual(got, want) {
		t.Errorf("EVE-K: got %v, want %v", got, want)
	}
}
