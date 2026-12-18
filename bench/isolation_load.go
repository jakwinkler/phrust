// Fixed-concurrency HTTP/1.1 client for the isolation benchmark.
// A connection owns one in-flight request. No retries, redirects or cookie jar.
// Every response is read to completion and checked before it is counted.
package main

import (
	"bufio"
	"bytes"
	"encoding/json"
	"flag"
	"fmt"
	"io"
	"net"
	"net/http"
	"os"
	"sort"
	"strings"
	"sync"
	"time"
)

func main() {
	address := flag.String("address", "127.0.0.1:8080", "loopback listener")
	host := flag.String("host", "localhost", "HTTP Host")
	path := flag.String("path", "/", "request path")
	count := flag.Int("clients", 64, "concurrent clients")
	duration := flag.Duration("duration", 10*time.Second, "time issuing requests")
	exact := flag.String("exact", "", "exact response body")
	marker := flag.String("marker", "", "required body substring")
	products := flag.Int("products", 0, "required number of product markers")
	minimum := flag.Int("min", 1, "minimum bytes")
	emcube := flag.Bool("emcube", false, "require emCube worker reset diagnostics")
	secure := flag.Bool("https", false, "send X-Forwarded-Proto https")
	flag.Parse()
	if *count < 1 || *duration <= 0 || (*exact == "" && *marker == "") || strings.ContainsAny(*path+*host, "\r\n") || !strings.HasPrefix(*path, "/") {
		panic("positive concurrency and duration, path and a response check required")
	}
	request := "GET " + *path + " HTTP/1.1\r\nHost: " + *host + "\r\nAccept: */*\r\nUser-Agent: PhrustIsolationBenchmark/1\r\n"
	if *secure {
		request += "X-Forwarded-Proto: https\r\n"
	}
	wire := []byte(request + "\r\n")
	var ready, finished sync.WaitGroup
	ready.Add(*count)
	finished.Add(*count)
	start := make(chan struct{})
	latencies := make([][]int64, *count)
	sizes := make([]int64, *count)
	var until time.Time
	for i := range latencies {
		go func() {
			defer finished.Done()
			conn, err := net.DialTimeout("tcp", *address, 5*time.Second)
			check(err)
			defer func() { conn.Close() }()
			reader := bufio.NewReader(conn)
			ready.Done()
			<-start
			for {
				before := time.Now()
				if !before.Before(until) {
					break
				}
				check(conn.SetDeadline(before.Add(20 * time.Second)))
				_, err = conn.Write(wire)
				check(err)
				res, err := http.ReadResponse(reader, nil)
				check(err)
				body, err := io.ReadAll(io.LimitReader(res.Body, 8<<20))
				check(err)
				check(res.Body.Close())
				elapsed := time.Since(before)
				if res.StatusCode != 200 || len(body) < *minimum || len(body) >= 8<<20 || (*exact != "" && string(body) != *exact) || !bytes.Contains(body, []byte(*marker)) ||
					(*products > 0 && (bytes.Count(body, []byte("data-product-id")) < *products ||
						!bytes.Contains(body, []byte("Vantori")) || !bytes.Contains(body, []byte("stylesheet")))) ||
					(*emcube && (res.Header.Get("X-Emcube-Canary") != "clean" ||
						res.Header.Get("X-Emcube-Unreset") != "0" ||
						res.Header.Get("X-Emcube-Session-Lock-Timeouts") != "0" ||
						res.Header.Get("X-Emcube-Session-Backend") != "redis")) {
					fmt.Fprintf(os.Stderr, "invalid response HTTP %d (%d bytes)\n", res.StatusCode, len(body))
					os.Exit(1)
				}
				sizes[i] += int64(len(body))
				latencies[i] = append(latencies[i], elapsed.Microseconds())
				if res.Close && time.Now().Before(until) {
					conn.Close()
					conn, err = net.DialTimeout("tcp", *address, 5*time.Second)
					check(err)
					reader.Reset(conn)
				}
			}
		}()
	}
	ready.Wait()
	began := time.Now()
	until = began.Add(*duration)
	close(start)
	finished.Wait()
	seconds := time.Since(began).Seconds()
	var values []int64
	var total int64
	for i, times := range latencies {
		if len(times) == 0 {
			panic("a client did not finish any request")
		}
		values = append(values, times...)
		total += sizes[i]
	}
	sort.Slice(values, func(i, j int) bool { return values[i] < values[j] })
	n := len(values)
	percentile := func(p int) float64 { return float64(values[(n*p-1)/100]) / 1000 }
	check(json.NewEncoder(os.Stdout).Encode(map[string]any{
		"requests": n, "seconds": seconds, "rps": float64(n) / seconds, "p50_ms": percentile(50),
		"p95_ms": percentile(95), "p99_ms": percentile(99), "bytes": total,
	}))
}
func check(err error) {
	if err != nil {
		panic(err)
	}
}
