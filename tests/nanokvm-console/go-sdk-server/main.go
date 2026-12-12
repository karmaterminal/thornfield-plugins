// A stand-in for a NanoKVM's MCP endpoint, built on the MCP SDK release NanoKVM-Go pins
// (github.com/modelcontextprotocol/go-sdk v1.6.1) and wired the way NanoKVM-Go wires it: a
// StreamableHTTPHandler with no options behind a bearer-key check. Its tools have NanoKVM-Go's
// names and parameter fields (names, JSON types, which are optional), so the SDK lists the same
// schema structure a box does. No NanoKVM-Go code is copied; descriptions are left out.
//
// Handlers do no input: each writes the action it stands for to a log, as does each HTTP request.
// It listens on loopback only.
package main

import (
	"context"
	"crypto/subtle"
	"encoding/json"
	"flag"
	"fmt"
	"log"
	"net"
	"net/http"
	"os"
	"strings"
	"sync"
	"time"

	"github.com/modelcontextprotocol/go-sdk/mcp"
)

// A field without omitempty is required in the schema the SDK derives, as on the box.

type typeTextIn struct {
	Text    string `json:"text"`
	DelayMS int    `json:"delayMs,omitempty"`
}

type typeTextOut struct {
	Typed        int    `json:"typed"`
	Skipped      string `json:"skipped,omitempty"`
	SkippedCount int    `json:"skippedCount"`
}

type pressKeysIn struct {
	Keys   []string `json:"keys"`
	HoldMS int      `json:"holdMs,omitempty"`
}

type moveMouseIn struct {
	Mode            string  `json:"mode"`
	X               float64 `json:"x,omitempty"`
	Y               float64 `json:"y,omitempty"`
	DeltaX          int     `json:"deltaX,omitempty"`
	DeltaY          int     `json:"deltaY,omitempty"`
	CoordinateSpace string  `json:"coordinateSpace,omitempty"`
}

type clickMouseIn struct {
	Button          string  `json:"button"`
	Clicks          int     `json:"clicks,omitempty"`
	Mode            string  `json:"mode,omitempty"`
	X               float64 `json:"x,omitempty"`
	Y               float64 `json:"y,omitempty"`
	CoordinateSpace string  `json:"coordinateSpace,omitempty"`
}

type scrollMouseIn struct {
	DeltaY int `json:"deltaY"`
}

type screenshotIn struct {
	Quality   int  `json:"quality,omitempty"`
	TimeoutMS *int `json:"timeoutMs,omitempty"`
	X         int  `json:"x,omitempty"`
	Y         int  `json:"y,omitempty"`
	W         int  `json:"w,omitempty"`
	H         int  `json:"h,omitempty"`
}

type screenshotOut struct {
	OK     bool `json:"ok"`
	Width  int  `json:"width"`
	Height int  `json:"height"`
}

type mediaCreateIn struct {
	SpeakerReceive bool `json:"speakerReceive,omitempty"`
	MicSend        bool `json:"micSend,omitempty"`
	VideoReceive   bool `json:"videoReceive,omitempty"`
	TTLSeconds     int  `json:"ttlSeconds,omitempty"`
}

type mediaTokenIn struct {
	Token string `json:"token"`
}

type okOut struct {
	OK bool `json:"ok"`
}

var (
	logMu sync.Mutex
	logs  *os.File
)

func record(kind string, detail any) {
	logMu.Lock()
	defer logMu.Unlock()
	line, _ := json.Marshal(map[string]any{"kind": kind, "detail": detail})
	logs.Write(append(line, '\n'))
}

func failed(text string) *mcp.CallToolResult {
	return &mcp.CallToolResult{Content: []mcp.Content{&mcp.TextContent{Text: text}}, IsError: true}
}

func mode(value, fallback string) string {
	if value = strings.ToLower(strings.TrimSpace(value)); value == "" {
		return fallback
	}
	return value
}

// The box refuses absolute coordinates outside 0..1 rather than clamping them.
func inRange(x, y float64) error {
	if x < 0 || x > 1 || y < 0 || y > 1 {
		return fmt.Errorf("x and y must lie in 0..1, got %g, %g", x, y)
	}
	return nil
}

func register(server *mcp.Server) {
	mcp.AddTool(server, &mcp.Tool{Name: "type_text", Description: "Type text."},
		func(_ context.Context, _ *mcp.CallToolRequest, in typeTextIn) (*mcp.CallToolResult, typeTextOut, error) {
			if len([]rune(in.Text)) > 1024 {
				return nil, typeTextOut{}, fmt.Errorf("text longer than 1024 characters")
			}
			var typed, skipped []rune
			for _, r := range in.Text {
				// The box types printable ASCII, tab and newline, and skips the rest.
				if (r >= 0x20 && r <= 0x7e) || r == '\n' || r == '\t' {
					typed = append(typed, r)
				} else {
					skipped = append(skipped, r)
				}
			}
			record("type_text", string(typed))
			return nil, typeTextOut{Typed: len(typed), Skipped: string(skipped), SkippedCount: len(skipped)}, nil
		})
	mcp.AddTool(server, &mcp.Tool{Name: "press_keys", Description: "Press one key chord."},
		func(_ context.Context, _ *mcp.CallToolRequest, in pressKeysIn) (*mcp.CallToolResult, okOut, error) {
			if len(in.Keys) == 0 {
				return nil, okOut{}, fmt.Errorf("no keys")
			}
			record("press_keys", in.Keys)
			return nil, okOut{OK: true}, nil
		})
	mcp.AddTool(server, &mcp.Tool{Name: "move_mouse", Description: "Move the pointer."},
		func(_ context.Context, _ *mcp.CallToolRequest, in moveMouseIn) (*mcp.CallToolResult, okOut, error) {
			switch mode(in.Mode, "absolute") {
			case "absolute":
				if err := inRange(in.X, in.Y); err != nil {
					return nil, okOut{}, err
				}
				record("move_mouse", []float64{in.X, in.Y})
			case "relative":
				record("move_mouse", []int{in.DeltaX, in.DeltaY})
			default:
				return nil, okOut{}, fmt.Errorf("mode must be absolute or relative")
			}
			return nil, okOut{OK: true}, nil
		})
	mcp.AddTool(server, &mcp.Tool{Name: "click_mouse", Description: "Click a button."},
		func(_ context.Context, _ *mcp.CallToolRequest, in clickMouseIn) (*mcp.CallToolResult, okOut, error) {
			m := mode(in.Mode, "relative")
			if m == "absolute" {
				if err := inRange(in.X, in.Y); err != nil {
					return nil, okOut{}, err
				}
			} else if m != "relative" {
				return nil, okOut{}, fmt.Errorf("mode must be absolute or relative")
			}
			record("click_mouse", map[string]string{"mode": m, "button": in.Button})
			return nil, okOut{OK: true}, nil
		})
	mcp.AddTool(server, &mcp.Tool{Name: "scroll_mouse", Description: "Scroll the wheel."},
		func(_ context.Context, _ *mcp.CallToolRequest, in scrollMouseIn) (*mcp.CallToolResult, okOut, error) {
			record("scroll_mouse", in.DeltaY)
			return nil, okOut{OK: true}, nil
		})
	mcp.AddTool(server, &mcp.Tool{Name: "screenshot", Description: "Capture the screen."},
		func(_ context.Context, _ *mcp.CallToolRequest, _ screenshotIn) (*mcp.CallToolResult, screenshotOut, error) {
			record("screenshot", nil)
			image := &mcp.ImageContent{Data: []byte{0xff, 0xd8, 0xff, 0xd9}, MIMEType: "image/jpeg"}
			return &mcp.CallToolResult{Content: []mcp.Content{image}}, screenshotOut{OK: true, Width: 1920, Height: 1080}, nil
		})
	mcp.AddTool(server, &mcp.Tool{Name: "media_session_help", Description: "Media protocol help."},
		func(_ context.Context, _ *mcp.CallToolRequest, _ struct{}) (*mcp.CallToolResult, okOut, error) {
			return nil, okOut{OK: true}, nil
		})
	mcp.AddTool(server, &mcp.Tool{Name: "media_session_create", Description: "Create a media session."},
		func(_ context.Context, _ *mcp.CallToolRequest, _ mediaCreateIn) (*mcp.CallToolResult, okOut, error) {
			record("media_session_create", nil)
			return nil, okOut{OK: true}, nil
		})
	mcp.AddTool(server, &mcp.Tool{Name: "media_session_status", Description: "Media session status."},
		func(_ context.Context, _ *mcp.CallToolRequest, _ mediaTokenIn) (*mcp.CallToolResult, okOut, error) {
			return failed("no such media session"), okOut{}, nil
		})
	mcp.AddTool(server, &mcp.Tool{Name: "media_session_close", Description: "Close a media session."},
		func(_ context.Context, _ *mcp.CallToolRequest, _ mediaTokenIn) (*mcp.CallToolResult, okOut, error) {
			return failed("no such media session"), okOut{}, nil
		})
}

// One log line per HTTP request, before any check.
func logRequests(next http.Handler) http.Handler {
	return http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		record("http", map[string]string{"method": r.Method, "session": r.Header.Get("Mcp-Session-Id")})
		next.ServeHTTP(w, r)
	})
}

// A box answers a missing or wrong Bearer key with 401 and a JSON error.
func requireKey(key string, next http.Handler) http.Handler {
	return http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		token, found := strings.CutPrefix(r.Header.Get("Authorization"), "Bearer ")
		token = strings.TrimSpace(token)
		if !found || token == "" || subtle.ConstantTimeCompare([]byte(token), []byte(key)) != 1 {
			w.Header().Set("Content-Type", "application/json; charset=utf-8")
			w.WriteHeader(http.StatusUnauthorized)
			w.Write([]byte(`{"error":"bad key"}`))
			return
		}
		next.ServeHTTP(w, r)
	})
}

func main() {
	addr := flag.String("addr", "127.0.0.1:0", "listen address")
	cert := flag.String("cert", "", "certificate (PEM)")
	key := flag.String("key", "", "private key (PEM)")
	apiKeyFile := flag.String("api-key-file", "", "file holding the MCP API key")
	logFile := flag.String("log", "", "file that receives one JSON line per HTTP request and per action")
	flag.Parse()

	apiKey, err := os.ReadFile(*apiKeyFile)
	if err != nil {
		log.Fatal(err)
	}
	if logs, err = os.OpenFile(*logFile, os.O_CREATE|os.O_WRONLY|os.O_APPEND, 0o600); err != nil {
		log.Fatal(err)
	}

	server := mcp.NewServer(&mcp.Implementation{Name: "nanokvm-stand-in", Version: "v0"}, &mcp.ServerOptions{
		Capabilities: &mcp.ServerCapabilities{Tools: &mcp.ToolCapabilities{ListChanged: true}},
	})
	register(server)
	handler := mcp.NewStreamableHTTPHandler(func(*http.Request) *mcp.Server { return server }, nil)
	mux := http.NewServeMux()
	mux.Handle("/api/mcp", logRequests(requireKey(strings.TrimSpace(string(apiKey)), handler)))

	listener, err := net.Listen("tcp", *addr)
	if err != nil {
		log.Fatal(err)
	}
	// The test reads the bound address from the first line of output.
	fmt.Println(listener.Addr().String())
	log.Fatal((&http.Server{Handler: mux, ReadHeaderTimeout: 10 * time.Second}).ServeTLS(listener, *cert, *key))
}
