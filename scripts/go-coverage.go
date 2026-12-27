// Run from the Go module root. The temporary overlay records actual branch
// outcomes. The unmodified suite remains the source of line and test counts.
package main

import (
	"bytes"
	"encoding/json"
	"encoding/xml"
	"errors"
	"fmt"
	"go/ast"
	"go/parser"
	"go/token"
	"io"
	"os"
	"os/exec"
	"path/filepath"
	"sort"
	"strconv"
)

type location struct {
	path string
	line int
}
type edit struct {
	at   int
	text string
}
type measurement struct {
	work    string
	replace map[string]string
	points  []location
}

func (m *measurement) instrument(file, path string) error {
	data, err := os.ReadFile(file)
	if err != nil {
		return err
	}
	set := token.NewFileSet()
	tree, err := parser.ParseFile(set, file, data, parser.SkipObjectResolution)
	if err != nil {
		return err
	}
	var edits []edit
	insert := func(pos token.Pos, text string) {
		edits = append(edits, edit{set.PositionFor(pos, false).Offset, text})
	}
	mark := func(pos token.Pos) int {
		id := len(m.points)
		m.points = append(m.points, location{path, set.PositionFor(pos, false).Line})
		return id
	}
	// Leave && and || in the original code. A skipped operand records neither
	// outcome. A value with a defined boolean type is evaluated just once.
	var condition func(ast.Expr)
	condition = func(expr ast.Expr) {
		if expr == nil {
			return
		}
		expr = ast.Unparen(expr)
		if b, ok := expr.(*ast.BinaryExpr); ok && (b.Op == token.LAND || b.Op == token.LOR) {
			condition(b.X)
			condition(b.Y)
			return
		}
		if n, ok := expr.(*ast.UnaryExpr); ok && n.Op == token.NOT {
			condition(n.X)
			return
		}
		id := mark(expr.Pos())
		mark(expr.Pos())
		insert(expr.Pos(), fmt.Sprintf("__mscOutcome(%d,", id))
		insert(expr.End(), ")")
	}
	ast.Inspect(tree, func(node ast.Node) bool {
		switch x := node.(type) {
		case *ast.IfStmt:
			condition(x.Cond)
		case *ast.ForStmt:
			condition(x.Cond)
		case *ast.CaseClause:
			insert(x.Colon+1, fmt.Sprintf(" __mscHit(%d);", mark(x.Case)))
		case *ast.CommClause:
			insert(x.Colon+1, fmt.Sprintf(" __mscHit(%d);", mark(x.Case)))
		}
		return true
	})
	if len(edits) == 0 {
		return nil
	}
	sort.SliceStable(edits, func(i, j int) bool { return edits[i].at < edits[j].at })
	var out bytes.Buffer
	last := 0
	for _, e := range edits {
		out.Write(data[last:e.at])
		out.WriteString(e.text)
		last = e.at
	}
	out.Write(data[last:])
	return m.overlay(file, out.Bytes())
}

func (m *measurement) overlay(file string, body []byte) error {
	path := filepath.Join(m.work, strconv.Itoa(len(m.replace))+".go")
	m.replace[file] = path
	return os.WriteFile(path, body, 0600)
}

// All test binaries append to the same file. Each process only writes the
// first hit for a given outcome. The merger takes the union across callers.
const helper = `package %s
import ("os";"strconv";"sync")
var __mscSeen sync.Map
func __mscHit(id int) {
 if _,loaded:=__mscSeen.LoadOrStore(id,true);loaded{return}
 f,err:=os.OpenFile(%q,os.O_APPEND|os.O_WRONLY,0600)
 if err!=nil { panic(err) }
 _,err=f.WriteString(strconv.Itoa(id)+"\n")
 if err!=nil { panic(err) }
 if err=f.Close();err!=nil { panic(err) }
}
func __mscOutcome[T ~bool](id int,v T)bool{
 if v { id++ }
 __mscHit(id)
 return bool(v)
}
`

func (m *measurement) prepare(root string) error {
	cmd := exec.Command("go", "list", "-mod=readonly", "-json=Name,Dir,GoFiles,CgoFiles", "./...")
	cmd.Stderr = os.Stderr
	raw, err := cmd.Output()
	if err != nil {
		return err
	}
	dec := json.NewDecoder(bytes.NewReader(raw))
	for {
		var p struct {
			Name, Dir         string
			GoFiles, CgoFiles []string
		}
		if err = dec.Decode(&p); err == io.EOF {
			break
		} else if err != nil {
			return err
		}
		start := len(m.points)
		for _, name := range append(p.GoFiles, p.CgoFiles...) {
			file := filepath.Join(p.Dir, name)
			path, err := filepath.Rel(root, file)
			if err != nil || !filepath.IsLocal(path) {
				return fmt.Errorf("source outside module: %s", file)
			}
			if err = m.instrument(file, filepath.ToSlash(path)); err != nil {
				return err
			}
		}
		if start == len(m.points) {
			continue
		}
		name := filepath.Join(p.Dir, "zz_msc_branch_coverage.go")
		if _, err := os.Lstat(name); !os.IsNotExist(err) {
			return fmt.Errorf("cannot overlay %s", name)
		}
		code := fmt.Sprintf(helper, p.Name, filepath.Join(m.work, "hits"))
		if err = m.overlay(name, []byte(code)); err != nil {
			return err
		}
	}
	return nil
}

type coverage struct {
	XMLName xml.Name `xml:"coverage"`
	Version int      `xml:"version,attr"`
	Files   []source `xml:"file"`
}
type source struct {
	Path  string `xml:"path,attr"`
	Lines []line `xml:"lineToCover"`
}
type line struct {
	Number  int  `xml:"lineNumber,attr"`
	Covered bool `xml:"covered,attr"`
	Total   int  `xml:"branchesToCover,attr"`
	Hits    int  `xml:"coveredBranches,attr"`
}

func (m *measurement) report(raw []byte) (coverage, error) {
	seen := make([]bool, len(m.points))
	for _, entry := range bytes.Fields(raw) {
		id, err := strconv.Atoi(string(entry))
		if err != nil || id < 0 || id >= len(seen) {
			return coverage{}, errors.New("invalid branch counter")
		}
		seen[id] = true
	}
	totals := map[location]line{}
	var order []location
	for id, loc := range m.points {
		l := totals[loc]
		if l.Total == 0 {
			order = append(order, loc)
		}
		l.Number = loc.line
		l.Total++
		if seen[id] {
			l.Hits++
			l.Covered = true
		}
		totals[loc] = l
	}
	sort.Slice(order, func(i, j int) bool {
		a, b := order[i], order[j]
		if a.path != b.path {
			return a.path < b.path
		}
		return a.line < b.line
	})
	result := coverage{Version: 1}
	for _, loc := range order {
		if len(result.Files) == 0 || result.Files[len(result.Files)-1].Path != loc.path {
			result.Files = append(result.Files, source{Path: loc.path})
		}
		file := &result.Files[len(result.Files)-1]
		file.Lines = append(file.Lines, totals[loc])
	}
	return result, nil
}
func run() error {
	root, err := os.Getwd()
	if err != nil {
		return err
	}
	if _, err = os.Stat("go.mod"); err != nil {
		return fmt.Errorf("run from a Go module root: %w", err)
	}
	dest := filepath.Join(root, "build", "sonar")
	if err = os.MkdirAll(dest, 0755); err != nil {
		return err
	}
	reportPath := filepath.Join(dest, "branches.xml")
	if err = os.Remove(reportPath); err != nil && !os.IsNotExist(err) {
		return err
	}
	dir, err := os.MkdirTemp(dest, ".branches-")
	if err != nil {
		return err
	}
	defer os.RemoveAll(dir)
	m := measurement{work: dir, replace: map[string]string{}}
	if err = m.prepare(root); err != nil {
		return err
	}
	overlay, err := json.Marshal(map[string]any{"Replace": m.replace})
	if err != nil {
		return err
	}
	manifest := filepath.Join(dir, "overlay.json")
	if err = os.WriteFile(manifest, overlay, 0600); err != nil {
		return err
	}
	hits := filepath.Join(dir, "hits")
	if err = os.WriteFile(hits, nil, 0600); err != nil {
		return err
	}
	// Vet and the normal Go test report belong to the unmodified run.
	cmd := exec.Command("go", "test", "-mod=readonly", "-count=1", "-vet=off", "-overlay="+manifest, "./...")
	cmd.Stderr = os.Stderr
	if output, err := cmd.Output(); err != nil {
		os.Stderr.Write(output)
		return err
	}
	data, err := os.ReadFile(hits)
	if err != nil {
		return err
	}
	report, err := m.report(data)
	if err != nil {
		return err
	}
	body, err := xml.MarshalIndent(report, "", "  ")
	if err != nil {
		return err
	}
	tmp := filepath.Join(dir, "coverage.xml")
	if err = os.WriteFile(tmp, append(body, '\n'), 0644); err != nil {
		return err
	}
	if err = os.Rename(tmp, reportPath); err != nil {
		return err
	}
	var covered int
	for _, file := range report.Files {
		for _, l := range file.Lines {
			covered += l.Hits
		}
	}
	fmt.Printf("Go branches covered %d/%d across %d files\n", covered, len(m.points), len(report.Files))
	return nil
}

func main() {
	if err := run(); err != nil {
		fmt.Fprintln(os.Stderr, err)
		os.Exit(1)
	}
}
