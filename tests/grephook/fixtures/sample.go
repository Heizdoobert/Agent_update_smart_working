package main

type Server struct {
	port int
}

func (s *Server) Start() error {
	return nil
}

func helper(x int) int {
	return x + 1
}

var Global = helper(1)
