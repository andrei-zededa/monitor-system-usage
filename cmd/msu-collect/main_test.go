package main

import "testing"

func TestByteSizeSet(t *testing.T) {
	tests := []struct {
		in      string
		want    int64
		wantErr bool
	}{
		{"", 0, false},
		{"0", 0, false},
		{"1024", 1024, false},
		{"100k", 100 << 10, false},
		{"100M", 100 << 20, false},
		{"2G", 2 << 30, false},
		{"1KB", 1 << 10, false},
		{"1mb", 1 << 20, false},
		{" 5m ", 5 << 20, false},
		{"abc", 0, true},
		{"-1", 0, true},
		{"1T", 0, true},
		{"b", 0, true},
		{"1.5G", 0, true},
	}
	for _, tc := range tests {
		var b byteSize
		err := b.Set(tc.in)
		if tc.wantErr {
			if err == nil {
				t.Errorf("Set(%q) = %d, want error", tc.in, b)
			}
			continue
		}
		if err != nil {
			t.Errorf("Set(%q): unexpected error %v", tc.in, err)
			continue
		}
		if int64(b) != tc.want {
			t.Errorf("Set(%q) = %d, want %d", tc.in, b, tc.want)
		}
	}
}

func TestByteSizeString(t *testing.T) {
	b := byteSize(200 << 20)
	if got := b.String(); got != "209715200" {
		t.Errorf("String() = %q, want 209715200", got)
	}
}
